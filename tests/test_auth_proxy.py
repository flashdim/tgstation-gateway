"""Exercise the optional auth overlay through a real Docker-provider Traefik."""

import base64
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
COMPOSE = ROOT / "examples/compose.traefik.yaml"
OVERLAY = ROOT / "examples/compose.traefik.auth.yaml"
HOST = "play.example.org"

BACKEND = r"""
import base64, hashlib, json, os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        data = json.dumps({"name": os.environ["FIXTURE_NAME"], "path": self.path,
                           "headers": dict(self.headers)}).encode()
        if self.headers.get("Upgrade", "").lower() == "websocket":
            accept = base64.b64encode(hashlib.sha1(
                (self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
            ).digest()).decode()
            self.send_response(101)
            self.send_header("Connection", "Upgrade")
            self.send_header("Upgrade", "websocket")
            self.send_header("Sec-WebSocket-Accept", accept)
            self.send_header("X-Fixture-Request", base64.b64encode(data).decode())
            self.end_headers()
        else:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    def log_message(self, *args):
        pass
ThreadingHTTPServer(("0.0.0.0", int(os.environ["FIXTURE_PORT"])), Handler).serve_forever()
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
            "GATEWAY_LANDING_IMAGE": os.environ["GATEWAY_TEST_BACKEND_IMAGE"],
            "GATEWAY_AUTH_IMAGE": f"{self.project}-auth:fixture",
            "GATEWAY_IMAGE": os.environ["GATEWAY_TEST_BACKEND_IMAGE"],
            "GATEWAY_IMAGE_POLICY": "local",
            "GATEWAY_SLOT_COUNT": "1",
            "GATEWAY_CLIENT_AUTH": "true",
            "GATEWAY_MANAGER_GPU": "false",
            "BYOND_SERVER": "tgstation:1337",
        }
        player_labels = self.manager_labels()
        override = {
            "services": {
                "landing": {
                    "entrypoint": ["python3", "-u", "-c", BACKEND],
                    "environment": {"FIXTURE_PORT": "8000", "FIXTURE_NAME": "landing"},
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
                "player": {
                    "image": os.environ["GATEWAY_TEST_BACKEND_IMAGE"],
                    "networks": ["edge"],
                    "entrypoint": ["python3", "-u", "-c", BACKEND],
                    "environment": {"FIXTURE_PORT": "8080", "FIXTURE_NAME": "player"},
                    "labels": player_labels,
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
            "up", "-d", "--no-build", "--pull", "never", "landing", "auth", "player"
        )
        self.wait_for(lambda: self.request("/_gateway/login")[0] == 200, "public login")
        self.wait_for(lambda: self.request("/")[0] == 302, "forward-auth middleware")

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

    def manager_labels(self):
        # Capture the manager's actual player labels without giving it daemon access.
        script = (ROOT / "examples/slot-manager.sh").read_text()
        for source, target in (
            ("/run/gateway-lock/manager.lock", self.work / "lock"),
            ("/run/gateway-lock/startup-generation", self.work / "generation"),
            ("/opt/gateway/seccomp.json", self.work / "seccomp"),
        ):
            script = script.replace(source, str(target))
        manager = self.work / "manager.sh"
        manager.write_text(script)
        (self.work / "seccomp").write_text("{}")
        fake = self.work / "docker"
        fake.write_text(
            '#!/bin/sh\ncase "$1 $2" in\n'
            '  "image inspect") echo sha256:fixture ;;\n'
            '  "volume inspect") case "$4" in *deployment*) echo "$GATEWAY_DEPLOYMENT_ID";; '
            '*slot*) echo 01;; *role*) case "$5" in *wine) echo wine;; *byond) echo byond;; *) echo data;; esac;; esac ;;\n'
            '  "run -d") printf "%s\\0" "$@" > "$ARGS"; exit 43 ;;\n'
            "esac\n"
        )
        fake.chmod(0o755)
        env = {
            **self.env,
            "PATH": f"{self.work}:{os.environ['PATH']}",
            "ARGS": str(self.work / "args"),
        }
        result = subprocess.run(
            ["sh", str(manager)], env=env, capture_output=True, text=True, timeout=10
        )
        self.assertEqual(result.returncode, 43, result.stderr)
        args = (self.work / "args").read_bytes().decode().split("\0")
        labels = [
            args[i + 1] for i, value in enumerate(args[:-1]) if value == "--label"
        ]
        self.assertTrue(
            any(label.startswith("traefik.http.routers.") for label in labels)
        )
        return labels

    def request(self, path, *, method="GET", body=None, headers=None, websocket=False):
        headers = {"Host": HOST, **(headers or {})}
        if websocket:
            headers.update(
                {
                    "Connection": "Upgrade",
                    "Upgrade": "websocket",
                    "Sec-WebSocket-Version": "13",
                    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
                }
            )
        conn = http.client.HTTPSConnection(
            "127.0.0.1", self.port, context=ssl._create_unverified_context(), timeout=3
        )
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            return (
                response.status,
                {k.lower(): v for k, v in response.getheaders()},
                response.read(),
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
            "logs", "--no-color", "traefik", "auth", "landing", "player"
        ).stdout
        self.fail(f"Timed out waiting for {description}: {last_error}\n{logs}")

    def test_auth_chain_for_http_and_websocket(self):
        ownership = self.run_compose(
            "exec",
            "-T",
            "auth",
            "python3",
            "-c",
            "import os; s=os.stat('/data'); print(os.getuid(), s.st_uid, s.st_gid)",
        ).stdout.strip()
        self.assertEqual(ownership, "65534 65534 65534")
        issued = self.run_compose(
            "exec", "-T", "auth", "python3", "/opt/gateway-auth/service.py", "issue"
        ).stdout.splitlines()
        client_id = issued[0].split(": ", 1)[1]
        key = issued[1].split(": ", 1)[1]
        status, _, page = self.request("/_gateway/login")
        self.assertEqual(status, 200)
        self.assertIn(b"<form", page)
        forged = {
            "X-Gateway-Client-ID": "forged-client",
            "X-Gateway-Session-ID": "forged-session",
            "X-Gateway-Role": "admin",
            "Authorization": "******",
        }
        for path in ("/", "/LGplayer01/api/websockets", "/_gateway/verify"):
            for websocket in (False, True):
                with self.subTest(path=path, websocket=websocket):
                    status, headers, _ = self.request(
                        path, headers=forged, websocket=websocket
                    )
                    self.assertEqual(status, 302)
                    self.assertEqual(
                        headers["location"], f"https://{HOST}/_gateway/login"
                    )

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
        cookie = headers["set-cookie"].split(";", 1)[0]
        session_id = self.run_compose(
            "exec",
            "-T",
            "auth",
            "python3",
            "-c",
            "import sqlite3; print(sqlite3.connect('/data/auth.db').execute('select id from sessions').fetchone()[0])",
        ).stdout.strip()
        sent = {**forged, "Cookie": f"{cookie}; other=private"}

        for path, name in (
            ("/", "landing"),
            ("/_gateway/verify", "landing"),
            ("/LGplayer01/", "player"),
            ("/LGplayer01/api/websockets", "player"),
        ):
            for websocket in (False, True):
                with self.subTest(path=path, websocket=websocket, authenticated=True):
                    status, headers, body = self.request(
                        path, headers=sent, websocket=websocket
                    )
                    self.assertEqual(status, 101 if websocket else 200)
                    if websocket:
                        self.assertEqual(
                            headers["sec-websocket-accept"],
                            "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=",
                        )
                        data = json.loads(
                            base64.b64decode(headers["x-fixture-request"])
                        )
                    else:
                        data = json.loads(body)
                    self.assertEqual((data["name"], data["path"]), (name, path))
                    received = {k.lower(): v for k, v in data["headers"].items()}
                    for header in ("cookie", "authorization", "x-gateway-role"):
                        self.assertNotIn(header, received)
                    if name == "landing":
                        self.assertEqual(received.get("x-gateway-client-id"), client_id)
                        self.assertEqual(
                            received.get("x-gateway-session-id"), session_id
                        )
                    else:
                        self.assertNotIn("x-gateway-client-id", received)
                        self.assertNotIn("x-gateway-session-id", received)

        self.run_compose("stop", "auth")
        self.wait_for(
            lambda: self.request("/")[0] in (404, 500, 502, 503, 504), "auth removal"
        )
        for path in ("/", "/LGplayer01/api/websockets"):
            for websocket in (False, True):
                with self.subTest(
                    path=path, websocket=websocket, auth_unavailable=True
                ):
                    status, _, _ = self.request(path, headers=sent, websocket=websocket)
                    self.assertNotIn(status, (200, 101))


if __name__ == "__main__":
    unittest.main()
