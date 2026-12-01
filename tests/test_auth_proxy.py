"""Exercise the authenticated Traefik route with a Selkies-shaped backend."""

import base64
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import time
import unittest
from urllib.parse import urlencode
import uuid


ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "compose.yaml"
OVERLAY = ROOT / "compose.auth.yaml"
HOST = "play.example.org"
MASTER_SECRET = "test-master-secret-" * 3

BACKEND = r"""
import base64, json, os, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
lock = threading.Lock()
tokens = {}
def frame(payload):
    data = payload.encode()
    return bytes([0x81, len(data)]) + data
class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path.split("?", 1)[0] != "/LGplayer01/api/tokens" or self.headers.get("Authorization") != "Bearer " + os.environ["MASTER_TOKEN"]:
            self.send_error(401)
            return
        value = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        with lock:
            tokens.clear()
            tokens.update(value)
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()
    def do_GET(self):
        if self.path.split("?", 1)[0] == "/LGplayer01/api/websockets":
            supplied = ""
            for item in self.headers.get("Sec-WebSocket-Protocol", "").split(","):
                item = item.strip()
                if item.startswith("selkies.token."):
                    supplied = base64.urlsafe_b64decode(item.removeprefix("selkies.token.") + "==").decode()
            with lock:
                grant = tokens.get(supplied)
            if not isinstance(grant, dict):
                self.send_error(401)
                return
            accept = base64.b64encode(__import__("hashlib").sha1(
                (self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
            ).digest()).decode()
            self.send_response(101)
            self.send_header("Connection", "Upgrade")
            self.send_header("Upgrade", "websocket")
            self.send_header("Sec-WebSocket-Accept", accept)
            self.send_header("Sec-WebSocket-Protocol", "selkies")
            self.end_headers()
            self.wfile.write(frame("AUTH_SUCCESS," + json.dumps({"role": grant["role"]})))
            self.wfile.flush()
            self.close_connection = True
            return
        if self.path.split("?", 1)[0] == "/LGplayer01/api/sessions":
            supplied = self.headers.get("Authorization", "").removeprefix("Bearer ")
            with lock:
                grant = tokens.get(supplied)
            if supplied != os.environ["MASTER_TOKEN"] and not isinstance(grant, dict):
                self.send_error(401)
                return
            data = b'{"sessions":[]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        data = json.dumps({"name": os.environ["FIXTURE_NAME"], "path": self.path,
                           "headers": dict(self.headers)}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def log_message(self, *args):
        pass
ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("FIXTURE_PORT", "8080"))), Handler).serve_forever()
"""


@unittest.skipUnless(
    os.environ.get("GATEWAY_TEST_BACKEND_IMAGE")
    and os.environ.get("GATEWAY_TEST_TRAEFIK_IMAGE"),
    "Set GATEWAY_TEST_BACKEND_IMAGE and GATEWAY_TEST_TRAEFIK_IMAGE to run Docker integration",
)
class AuthProxyTest(unittest.TestCase):
    def setUp(self):
        self.project = f"authproxy{uuid.uuid4().hex[:12]}"
        self.network = f"{self.project}-edge"
        self.work = ROOT / "tests" / f".{self.project}"
        self.work.mkdir(mode=0o755)
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)
        self.env = {
            **os.environ,
            "GATEWAY_DEPLOYMENT_ID": self.project,
            "GATEWAY_PLAY_HOST": HOST,
            "GATEWAY_TRAEFIK_NETWORK": self.network,
            "GATEWAY_TRAEFIK_ENTRYPOINT": "https",
            "GATEWAY_AUTH_PROXY_IP": "127.0.0.1",
            "GATEWAY_SELKIES_MASTER_SECRET": MASTER_SECRET,
            "GATEWAY_LANDING_IMAGE": os.environ["GATEWAY_TEST_BACKEND_IMAGE"],
            "GATEWAY_AUTH_IMAGE": f"{self.project}-auth:fixture",
            "GATEWAY_PLAYER_IMAGE": os.environ["GATEWAY_TEST_BACKEND_IMAGE"],
            "GATEWAY_IMAGE_POLICY": "local",
            "GATEWAY_SLOT_COUNT": "1",
            "GATEWAY_CLIENT_AUTH": "true",
            "GATEWAY_MANAGER_GPU": "false",
            "BYOND_SERVER": "tgstation:1337",
        }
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
        override = {
            "services": {
                "landing": {
                    "entrypoint": ["python3", "-u", "-c", BACKEND],
                    "environment": {
                        "FIXTURE_NAME": "landing",
                        "FIXTURE_PORT": "8000",
                    },
                    "healthcheck": {"disable": True},
                },
                "traefik": {
                    "image": os.environ["GATEWAY_TEST_TRAEFIK_IMAGE"],
                    "networks": ["edge"],
                    "ports": ["127.0.0.1::8443"],
                    "volumes": ["/var/run/docker.sock:/var/run/docker.sock:ro"],
                    "command": [
                        "--providers.docker=true",
                        "--providers.docker.exposedbydefault=false",
                        f"--providers.docker.constraints=Label(`io.tgstation-gateway.deployment`,`{self.project}`)",
                        "--entrypoints.https.address=:8443",
                    ],
                },
                "player01": {
                    "image": os.environ["GATEWAY_TEST_BACKEND_IMAGE"],
                    "container_name": f"{self.project}-player01",
                    "networks": ["gateway_backend"],
                    "entrypoint": ["python3", "-u", "-c", BACKEND],
                    "environment": {
                        "FIXTURE_NAME": "player",
                        "MASTER_TOKEN": master_token,
                    },
                    "labels": {
                        "io.tgstation-gateway.project": "tgstation-gateway",
                        "io.tgstation-gateway.deployment": self.project,
                    },
                },
            }
        }
        override_path = self.work / "override.json"
        override_path.write_text(json.dumps(override))
        self.compose = [
            "docker",
            "compose",
            "-p",
            self.project,
            "-f",
            str(COMPOSE),
            "-f",
            str(OVERLAY),
            "-f",
            str(override_path),
        ]
        self.docker("network", "create", self.network)
        self.addCleanup(self.cleanup_docker)
        self.docker(
            "build",
            "--pull=false",
            "-f",
            str(ROOT / "auth/Dockerfile"),
            "-t",
            self.env["GATEWAY_AUTH_IMAGE"],
            str(ROOT),
        )
        self.run_compose("up", "-d", "--no-build", "--pull", "never", "traefik")
        proxy = self.run_compose("ps", "-q", "traefik").stdout.strip()
        details = json.loads(self.docker("inspect", proxy).stdout)[0]
        self.env["GATEWAY_AUTH_PROXY_IP"] = details["NetworkSettings"]["Networks"][
            self.network
        ]["IPAddress"]
        port = self.docker("port", proxy, "8443/tcp").stdout.strip()
        self.port = int(port.rsplit(":", 1)[1])
        self.run_compose(
            "up", "-d", "--no-build", "--pull", "never", "landing", "auth", "player01"
        )
        self.wait_for(lambda: self.request("/_gateway/login")[0] == 200, "public login")
        self.wait_for(
            lambda: self.request("/_gateway/ownership")[0] == 401, "gateway recovery"
        )

    def docker(self, *args):
        return subprocess.run(
            ["docker", *args],
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def run_compose(self, *args):
        return subprocess.run(
            [*self.compose, *args],
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def cleanup_docker(self):
        subprocess.run(
            [*self.compose, "down", "--volumes", "--remove-orphans"],
            env=self.env,
            capture_output=True,
            timeout=60,
        )
        subprocess.run(
            ["docker", "network", "rm", self.network], capture_output=True, timeout=30
        )
        subprocess.run(
            ["docker", "image", "rm", self.env["GATEWAY_AUTH_IMAGE"]],
            capture_output=True,
            timeout=30,
        )

    def request(self, path, *, method="GET", body=None, headers=None, websocket=False):
        headers = {"Host": HOST, **(headers or {})}
        if websocket:
            headers.update(
                {
                    "Connection": "Upgrade",
                    "Upgrade": "websocket",
                    "Sec-WebSocket-Version": "13",
                    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
                    "Sec-WebSocket-Protocol": "selkies, selkies.token.Zm9yZ2Vk",
                }
            )
        conn = http.client.HTTPSConnection(
            "127.0.0.1", self.port, context=ssl._create_unverified_context(), timeout=5
        )
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            data = b""
            if response.status == 101:
                first, second = response.fp.read(2)
                size = second & 0x7F
                if size == 126:
                    size = int.from_bytes(response.fp.read(2), "big")
                elif size == 127:
                    size = int.from_bytes(response.fp.read(8), "big")
                data = response.fp.read(size)
            else:
                data = response.read()
            return (
                response.status,
                {k.lower(): v for k, v in response.getheaders()},
                data,
            )
        finally:
            conn.close()

    def wait_for(self, predicate, description):
        last_error = None
        for _ in range(100):
            try:
                if predicate():
                    return
            except (OSError, http.client.HTTPException) as exc:
                last_error = exc
            time.sleep(0.2)
        logs = self.run_compose(
            "logs", "--no-color", "traefik", "auth", "landing", "player01"
        ).stdout
        self.fail(f"Timed out waiting for {description}: {last_error}\n{logs}")

    def issue_key(self):
        issued = self.run_compose(
            "run", "--rm", "-T", "--no-deps", "auth", "issue"
        ).stdout
        client_id = issued.split("Client ID: ", 1)[1].splitlines()[0]
        key = issued.split("Key: ", 1)[1].splitlines()[0]
        return client_id, key

    def login(self, key):
        status, headers, _ = self.request(
            "/_gateway/login",
            method="POST",
            body=urlencode({"key": key}),
            headers={
                "Origin": f"https://{HOST}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        self.assertEqual(status, 200)
        return headers["set-cookie"].split(";", 1)[0]

    def test_gateway_enforces_slot_roles_and_selkie_token_subprotocol(self):
        status, headers, payload = self.request(
            "/api/session/init",
            method="POST",
            headers={"Origin": f"https://{HOST}"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertNotIn("set-cookie", headers)
        guest_token = json.loads(payload)["token"]
        self.assertEqual(len(guest_token), 43)
        guest_headers = {"Authorization": "Bearer " + guest_token}
        self.assertEqual(
            self.request("/_gateway/ownership", headers=guest_headers)[0], 200
        )
        self.assertEqual(self.request("/_gateway/ownership")[0], 401)
        client_id, owner_key = self.issue_key()
        owner_cookie = self.login(owner_key)
        status, headers, _ = self.request("/")
        self.assertEqual(status, 200)

        forged = {
            "Cookie": f"{owner_cookie}; other=private",
            "X-Gateway-Client-ID": "forged-client",
            "X-Gateway-Session-ID": "forged-session",
            "X-Gateway-Role": "admin",
            "Authorization": "******",
        }
        status, _, _ = self.request("/_gateway/ownership", headers=forged)
        self.assertEqual(status, 401)
        del forged["Authorization"]
        status, _, _ = self.request(
            "/slots/LGplayer01/join",
            method="POST",
            body='{"intent":"play"}',
            headers={
                **forged,
                "Origin": f"https://{HOST}",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(status, 200)
        status, headers, ownership = self.request("/_gateway/ownership", headers=forged)
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-store")
        snapshot = json.loads(ownership)
        self.assertEqual(set(snapshot), {"ownership", "idle_seconds"})
        self.assertEqual(snapshot["ownership"], {"LGplayer01": "yours"})
        self.assertEqual(set(snapshot["idle_seconds"]), {"LGplayer01"})
        countdown = snapshot["idle_seconds"]["LGplayer01"]
        self.assertIs(type(countdown), int)
        self.assertGreaterEqual(countdown, 0)
        self.assertLessEqual(countdown, 30)

        status, headers, message = self.request(
            "/LGplayer01/api/websockets?token=forged",
            headers={**forged, "Origin": f"https://{HOST}"},
            websocket=True,
        )
        proxy_logs = self.run_compose("logs", "--no-color", "auth").stdout
        self.assertEqual(status, 101, f"{message!r}\n{proxy_logs}")
        self.assertEqual(headers["sec-websocket-protocol"], "selkies")
        self.assertIn(b'"role": "controller"', message)
        self.assertNotIn(b"forged", message)

        status, _, _ = self.request(
            "/slots/LGplayer01/join",
            method="POST",
            body='{"intent":"watch"}',
            headers={
                **guest_headers,
                "Origin": f"https://{HOST}",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(status, 200)
        status, _, message = self.request(
            "/LGplayer01/api/websockets",
            headers={**guest_headers, "Origin": f"https://{HOST}"},
            websocket=True,
        )
        self.assertEqual(status, 101)
        self.assertIn(b'"role": "viewer"', message)

        _, viewer_key = self.issue_key()
        viewer_cookie = self.login(viewer_key)
        status, _, ownership = self.request(
            "/_gateway/ownership", headers={"Cookie": viewer_cookie}
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(ownership),
            {"ownership": {"LGplayer01": "occupied"}, "idle_seconds": {}},
        )
        status, _, _ = self.request(
            "/slots/LGplayer01/join",
            method="POST",
            body='{"intent":"watch"}',
            headers={
                "Cookie": viewer_cookie,
                "Origin": f"https://{HOST}",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(status, 200)
        for route in (
            "/LGplayer01/api/files/",
            "/LGplayer01/api/tokens",
            "/LGplayer01/api/switch",
            "/LGplayer02/api/sessions",
        ):
            status, _, _ = self.request(route, headers={"Cookie": viewer_cookie})
            self.assertNotEqual(status, 200, route)
        status, headers, message = self.request(
            "/LGplayer01/api/websockets",
            headers={"Cookie": viewer_cookie, "Origin": f"https://{HOST}"},
            websocket=True,
        )
        self.assertEqual(status, 101)
        self.assertEqual(headers["sec-websocket-protocol"], "selkies")
        self.assertIn(b'"role": "viewer"', message)

        self.run_compose("stop", "auth")
        self.wait_for(
            lambda: (
                self.request("/_gateway/ownership", headers=forged)[0]
                in (404, 500, 502, 503, 504)
            ),
            "auth service failure",
        )
        status, _, _ = self.request(
            "/LGplayer01/api/websockets",
            headers={"Cookie": owner_cookie, "Origin": f"https://{HOST}"},
            websocket=True,
        )
        self.assertNotEqual(status, 101)


if __name__ == "__main__":
    unittest.main()
