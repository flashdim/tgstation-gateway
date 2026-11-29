"""Verify gateway roles and fencing against the pinned Selkies runtime image."""

import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import time
import unittest
from urllib.parse import urlencode
import uuid


ROOT = Path(__file__).resolve().parents[1]
MASTER_SECRET = "selkies-role-integration-secret-48-bytes"
CLIENT_IMAGE = os.environ.get(
    "GATEWAY_TEST_CLIENT_IMAGE",
    "python:3.12-alpine@sha256:c5ba3deef00c7758561a0f03c26f44f10589263d40e732b8748e0d1f38f6dd89",
)

CLIENT_PROBE = r"""
import http.client, json, os, socket, time
host = os.environ["GATEWAY_HOST"]
cookie = os.environ["GATEWAY_COOKIE"]
def request(method, path, body=None, origin=False):
    conn = http.client.HTTPConnection(host, 8000, timeout=10)
    headers = {"Host": "gateway.test", "Cookie": cookie}
    if origin:
        headers.update({"Origin": "https://gateway.test", "Content-Type": "application/json"})
    conn.request(method, path, body, headers)
    response = conn.getresponse()
    result = response.status, response.read()
    conn.close()
    return result
def exact(stream, size):
    result = b""
    while len(result) < size:
        part = stream.read(size - len(result))
        if not part:
            raise EOFError
        result += part
    return result
def frame(sock):
    first, second = exact(sock, 2)
    size = second & 127
    if size == 126:
        size = int.from_bytes(exact(sock, 2), "big")
    elif size == 127:
        size = int.from_bytes(exact(sock, 8), "big")
    return first & 15, exact(sock, size)
def send(sock, opcode, payload):
    mask = b"gwte"
    size = len(payload)
    if size < 126:
        header = bytes([0x80 | opcode, 0x80 | size])
    elif size < 65536:
        header = bytes([0x80 | opcode, 0x80 | 126]) + size.to_bytes(2, "big")
    else:
        header = bytes([0x80 | opcode, 0x80 | 127]) + size.to_bytes(8, "big")
    sock.sendall(header + mask + bytes(value ^ mask[index % 4] for index, value in enumerate(payload)))
def connect():
    sock = socket.create_connection((host, 8000), timeout=10)
    sock.settimeout(8)
    request = (
        "GET /LGplayer01/api/websockets?token=forged HTTP/1.1\r\n"
        "Host: gateway.test\r\nOrigin: https://gateway.test\r\n"
        f"Cookie: {cookie}\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
        "Sec-WebSocket-Protocol: selkies, selkies.token.Zm9yZ2Vk\r\n\r\n"
    )
    sock.sendall(request.encode())
    stream = sock.makefile("rb")
    status = stream.readline().decode().strip()
    headers = []
    while True:
        line = stream.readline()
        if line in (b"\r\n", b""):
            break
        headers.append(line.decode().strip())
    if "101" not in status or "Sec-WebSocket-Protocol: selkies" not in headers:
        raise AssertionError(f"WebSocket upgrade failed: {status} {headers}")
    opcode, auth = frame(stream)
    if opcode != 1 or not auth.startswith(b"AUTH_SUCCESS,"):
        raise AssertionError(f"missing Selkies role verdict: {auth!r}")
    return sock, stream, json.loads(auth.split(b",", 1)[1])
role = os.environ["GATEWAY_ROLE"]
for path in ("/LGplayer01/api/files/", "/LGplayer01/api/tokens",
             "/LGplayer01/api/switch", "/LGplayer02/api/sessions"):
    status, _ = request("GET", path)
    if status == 200:
        raise AssertionError(f"viewer reached privileged/cross-slot API: {path}")
sock, stream, verdict = connect()
if verdict.get("role") != role:
    raise AssertionError(f"wrong Selkies role: {verdict}")
send(sock, 1, b"kd,65")
if role == "controller":
    time.sleep(0.25)
    send(sock, 1, b"ku,65")
if role == "viewer":
    time.sleep(0.25)
    sock.close()
    print(json.dumps({"role": role, "input_sent": True}))
    raise SystemExit(0)
status, _ = request("GET", "/LGplayer01/api/sessions?token=forged")
if status != 200:
    raise AssertionError(f"controller API request did not use its secure token: {status}")
if os.environ.get("GATEWAY_RELEASE") != "true":
    sock.close()
    print(json.dumps({"role": role, "input_sent": True}))
    raise SystemExit(0)
status, _ = request("POST", "/slots/LGplayer01/release", "{}", origin=True)
if status != 200:
    raise AssertionError(f"release failed: {status}")
deadline = time.monotonic() + 6
while time.monotonic() < deadline:
    sock.settimeout(max(deadline - time.monotonic(), 0.001))
    try:
        opcode, payload = frame(stream)
    except socket.timeout as exc:
        raise AssertionError("established controller socket timed out after release") from exc
    except (EOFError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
        print(json.dumps({"role": role, "input_sent": True, "fenced": True}))
        break
    if opcode == 8:
        print(json.dumps({"role": role, "input_sent": True, "fenced": True}))
        break
    if opcode == 9:
        send(sock, 10, payload)
else:
    raise AssertionError("established controller socket survived release")
sock.close()
"""


@unittest.skipUnless(
    os.environ.get("GATEWAY_TEST_SELKIES_IMAGE"),
    "Set GATEWAY_TEST_SELKIES_IMAGE to the supported Selkies image for integration",
)
class SelkiesGatewayTest(unittest.TestCase):
    def setUp(self):
        self.project = f"selkies{uuid.uuid4().hex[:12]}"
        self.network = f"{self.project}-private"
        self.gateway_image = f"{self.project}-gateway:fixture"
        self.auth_volume = f"{self.project}-auth"
        self.containers = []
        self.addCleanup(self.cleanup)
        subnet = self.available_subnet()
        self.run_docker("network", "create", "--subnet", str(subnet), self.network)
        self.player_ip = str(subnet.network_address + 2)
        self.gateway_ip = str(subnet.network_address + 3)
        self.client_ip = str(subnet.network_address + 4)
        self.run_docker(
            "build",
            "--pull=false",
            "-f",
            "auth/Dockerfile",
            "-t",
            self.gateway_image,
            ".",
        )
        self.run_docker("volume", "create", self.auth_volume)
        player_name = f"{self.project}-player01"
        master_token = (
            base64.urlsafe_b64encode(
                hmac.new(
                    MASTER_SECRET.encode(),
                    b"tgstation-gateway/selkies-master/v1\x00"
                    + self.project.encode()
                    + b"\x00LGplayer01",
                    hashlib.sha256,
                ).digest()
            )
            .rstrip(b"=")
            .decode()
        )
        self.run_docker(
            "run",
            "-d",
            "--name",
            player_name,
            "--network",
            self.network,
            "--ip",
            self.player_ip,
            "--shm-size",
            "6g",
            "-e",
            "SELKIES_ENABLE_HTTPS=false",
            "-e",
            "SELKIES_MODE=websockets",
            "-e",
            "SELKIES_SUBFOLDER=/LGplayer01/",
            "-e",
            f"SELKIES_MASTER_TOKEN={master_token}",
            "-e",
            "SELKIES_ALLOWED_ORIGINS=https://gateway.test",
            "-e",
            "SELKIES_ENABLE_COLLAB=false",
            "-e",
            "SELKIES_FILE_TRANSFERS=none",
            "-e",
            "SELKIES_PRINTING_ENABLED=false",
            os.environ["GATEWAY_TEST_SELKIES_IMAGE"],
        )
        self.containers.append(player_name)
        gateway_name = f"{self.project}-gateway"
        self.run_docker(
            "run",
            "-d",
            "--name",
            gateway_name,
            "--network",
            self.network,
            "--ip",
            self.gateway_ip,
            "-e",
            f"GATEWAY_DEPLOYMENT_ID={self.project}",
            "-e",
            "GATEWAY_PLAY_HOST=gateway.test",
            "-e",
            "GATEWAY_SLOT_COUNT=1",
            "-e",
            f"GATEWAY_AUTH_PROXY_IP={self.client_ip}",
            "-e",
            f"GATEWAY_SELKIES_MASTER_SECRET={MASTER_SECRET}",
            "-v",
            f"{self.auth_volume}:/data",
            self.gateway_image,
            "serve",
        )
        self.containers.append(gateway_name)
        self.run_docker(
            "run",
            "-d",
            "--name",
            f"{self.project}-client",
            "--network",
            self.network,
            "--ip",
            self.client_ip,
            CLIENT_IMAGE,
            "sleep",
            "180",
        )
        self.containers.append(f"{self.project}-client")
        self.client_name = f"{self.project}-client"
        self.wait_for_player()
        _, owner_key = self.issue_key()
        _, viewer_key = self.issue_key()
        self.owner_cookie = self.login(owner_key)
        self.viewer_cookie = self.login(viewer_key)
        self.assertEqual(self.join(self.owner_cookie, "play"), "controller")
        self.assertEqual(self.join(self.viewer_cookie, "watch"), "viewer")
        self.start_input_probe()

    def run_docker(self, *args, **kwargs):
        return subprocess.run(
            ["docker", *args],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
            **kwargs,
        )

    def available_subnet(self):
        used = []
        network_ids = self.run_docker("network", "ls", "-q").stdout.splitlines()
        for network_id in network_ids:
            networks = json.loads(
                self.run_docker("network", "inspect", network_id).stdout
            )
            ipam = networks[0].get("IPAM") or {}
            for config in ipam.get("Config") or []:
                if config.get("Subnet"):
                    used.append(ipaddress.ip_network(config["Subnet"]))
        start = int(self.project[-4:], 16) % (16 * 256)
        for offset in range(16 * 256):
            candidate_id = (start + offset) % (16 * 256)
            candidate = ipaddress.ip_network(
                f"172.{16 + candidate_id // 256}.{candidate_id % 256}.0/24"
            )
            if not any(candidate.overlaps(network) for network in used):
                return candidate
        self.fail("no free private Docker subnet for the Selkies integration test")

    def cleanup(self):
        for name in reversed(self.containers):
            subprocess.run(
                ["docker", "rm", "-f", name], capture_output=True, timeout=30
            )
        subprocess.run(
            ["docker", "volume", "rm", self.auth_volume],
            capture_output=True,
            timeout=30,
        )
        subprocess.run(
            ["docker", "network", "rm", self.network], capture_output=True, timeout=30
        )
        subprocess.run(
            ["docker", "image", "rm", self.gateway_image],
            capture_output=True,
            timeout=30,
        )

    def wait_for_player(self):
        for _ in range(120):
            logs = subprocess.run(
                ["docker", "logs", self.containers[0]],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if "WebSocket server will accept connections" in logs.stdout + logs.stderr:
                return
            time.sleep(1)
        self.fail("Selkies did not become ready")

    def issue_key(self):
        result = self.run_docker("exec", self.containers[1], "/gateway", "issue").stdout
        return (
            result.split("Client ID: ", 1)[1].splitlines()[0],
            result.split("Key: ", 1)[1].splitlines()[0],
        )

    def login(self, key):
        script = """
import http.client, os
c=http.client.HTTPConnection(os.environ["GATEWAY_HOST"],8000)
c.request("POST","/_gateway/login","key="+os.environ["GATEWAY_KEY"],
 {"Host":"gateway.test","Origin":"https://gateway.test",
  "Content-Type":"application/x-www-form-urlencoded"})
r=c.getresponse(); print(r.getheader("Set-Cookie").split(";",1)[0]); r.read()
if r.status != 200: raise SystemExit(r.status)
"""
        return self.client_exec(script, GATEWAY_KEY=key).stdout.strip()

    def join(self, cookie, intent):
        script = """
import http.client, json, os
c=http.client.HTTPConnection(os.environ["GATEWAY_HOST"],8000)
c.request("POST","/slots/LGplayer01/join",json.dumps({"intent":os.environ["GATEWAY_INTENT"]}),
 {"Host":"gateway.test","Origin":"https://gateway.test","Content-Type":"application/json",
  "Cookie":os.environ["GATEWAY_COOKIE"]})
r=c.getresponse(); print(r.status, r.read().decode())
"""
        result = self.client_exec(
            script, GATEWAY_COOKIE=cookie, GATEWAY_INTENT=intent
        ).stdout
        status, body = result.split(" ", 1)
        if int(status) != 200:
            raise AssertionError(f"join failed: {status} {body}")
        return json.loads(body)["role"]

    def client_exec(self, script, **environment):
        args = ["docker", "exec", "-i"]
        args += ["-e", f"GATEWAY_HOST={self.containers[1]}"]
        for key, value in environment.items():
            args += ["-e", f"{key}={value}"]
        args += [self.client_name, "python3", "-c", script]
        return subprocess.run(
            args,
            input="",
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def start_input_probe(self):
        self.run_docker(
            "exec",
            "-d",
            "--user",
            "1000",
            self.containers[0],
            "sh",
            "-c",
            'display="$(basename "$(find /tmp/.X11-unix -maxdepth 1 -name "X*" | head -1)")"; '
            'DISPLAY=":${display#X}" xev -name gateway-role-input -event keyboard '
            ">/tmp/gateway-role-input.log 2>&1",
        )
        for _ in range(20):
            result = subprocess.run(
                [
                    "docker",
                    "exec",
                    "--user",
                    "1000",
                    self.containers[0],
                    "sh",
                    "-c",
                    'DISPLAY="$(basename "$(find /tmp/.X11-unix -maxdepth 1 -name "X*" | head -1)")"; '
                    'DISPLAY=":${DISPLAY#X}" xdotool search --onlyvisible --name gateway-role-input',
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode == 0 and result.stdout.strip():
                window = result.stdout.splitlines()[0]
                self.run_docker(
                    "exec",
                    "--user",
                    "1000",
                    self.containers[0],
                    "sh",
                    "-c",
                    'display="$(basename "$(find /tmp/.X11-unix -maxdepth 1 -name "X*" | head -1)")"; '
                    f'DISPLAY=":${{display#X}}" xdotool windowactivate --sync {window}',
                )
                return
            time.sleep(0.5)
        self.fail("Selkies X11 display did not provide an input probe")

    def probe_stream(self, cookie, role, release=False):
        script = CLIENT_PROBE
        env = {
            "GATEWAY_COOKIE": cookie,
            "GATEWAY_ROLE": role,
        }
        if release:
            env["GATEWAY_RELEASE"] = "true"
        result = self.client_exec(script, **env)
        output = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(output["role"], role)
        if release:
            self.assertTrue(output["fenced"])

    def test_controller_input_viewer_denial_and_release_fence(self):
        player = self.containers[0]
        self.run_docker("exec", player, "sh", "-c", ": > /tmp/gateway-role-input.log")
        time.sleep(4)
        self.probe_stream(self.owner_cookie, "controller")
        time.sleep(4)
        controller_events = self.run_docker(
            "exec",
            player,
            "sh",
            "-c",
            "grep -c 'KeyPress event' /tmp/gateway-role-input.log || true",
        ).stdout.strip()
        self.assertGreater(
            int(controller_events or 0), 0, "controller input did not reach X11"
        )
        self.run_docker("exec", player, "sh", "-c", ": > /tmp/gateway-role-input.log")
        time.sleep(4)
        self.probe_stream(self.viewer_cookie, "viewer")
        time.sleep(1)
        viewer_events = self.run_docker(
            "exec",
            player,
            "sh",
            "-c",
            "grep -c 'KeyPress event' /tmp/gateway-role-input.log || true",
        ).stdout.strip()
        self.assertEqual(int(viewer_events or 0), 0, "viewer input reached X11")
        time.sleep(4)
        self.probe_stream(self.owner_cookie, "controller", release=True)


if __name__ == "__main__":
    unittest.main()
