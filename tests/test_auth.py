import hashlib
import http.client
import importlib.util
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from urllib.parse import urlencode


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gateway_auth", ROOT / "auth/service.py")
auth = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(auth)


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.path = ROOT / "tests" / f".auth-test-{secrets.token_hex(12)}.db"
        self.store = auth.Store(str(self.path))
        self.server = auth.Server(
            ("127.0.0.1", 0), self.store, "https://gateway.example", ["127.0.0.1"]
        )
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        for suffix in ("", "-journal", "-wal", "-shm"):
            Path(str(self.path) + suffix).unlink(missing_ok=True)

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_port, timeout=5
        )
        headers = {"X-Forwarded-Proto": "https"} if headers is None else headers
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def post(self, path, body="", **headers):
        return self.request(
            "POST",
            path,
            body,
            {
                "X-Forwarded-Proto": "https",
                "Origin": "https://gateway.example",
                "Content-Type": "application/x-www-form-urlencoded",
                **headers,
            },
        )

    def login(self, key):
        status, headers, _ = self.post("/_gateway/login", urlencode({"key": key}))
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";", 1)[0], headers["Set-Cookie"]

    def verify(self, cookie):
        return self.request(
            "GET",
            "/_gateway/verify",
            headers={"X-Forwarded-Proto": "https", "Cookie": cookie},
        )

    def test_issue_login_persistence_and_independent_logout(self):
        client_id, key = self.store.issue()
        self.assertRegex(client_id, auth.ID_RE)
        self.assertRegex(key, auth.TOKEN_RE)
        self.assertEqual(len(key), 43)
        first, set_cookie = self.login(key)
        second, _ = self.login(key)
        for attribute in (
            "Secure",
            "HttpOnly",
            "SameSite=Lax",
            "Path=/",
            "Max-Age=86400",
        ):
            self.assertIn(attribute, set_cookie)
        self.assertNotIn("Domain=", set_cookie)
        status, headers, _ = self.verify(first)
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Gateway-Client-ID"], client_id)
        self.assertRegex(headers["X-Gateway-Session-ID"], auth.ID_RE)
        status, _, page = self.request(
            "GET",
            "/_gateway/logout",
            headers={"X-Forwarded-Proto": "https", "Cookie": first},
        )
        self.assertEqual(status, 200)
        self.assertIn(b'action="/_gateway/logout"', page)
        self.assertNotEqual(
            headers["X-Gateway-Session-ID"],
            self.verify(second)[1]["X-Gateway-Session-ID"],
        )
        self.assertEqual(
            auth.Store(str(self.path)).authenticate(first.split("=", 1)[1])[0],
            client_id,
        )
        with sqlite3.connect(self.path) as db:
            key_hash = db.execute("SELECT key_hash FROM clients").fetchone()[0]
            token_hash = db.execute(
                "SELECT token_hash FROM sessions LIMIT 1"
            ).fetchone()[0]
        self.assertEqual(key_hash, hashlib.sha256(key.encode()).digest())
        self.assertNotIn(key.encode(), self.path.read_bytes())
        self.assertNotIn(first.split("=", 1)[1].encode(), self.path.read_bytes())
        self.assertEqual(len(token_hash), 32)
        status, headers, _ = self.post("/_gateway/logout", Cookie=first)
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        self.assertEqual(self.verify(first)[0], 302)
        self.assertEqual(self.verify(second)[0], 200)

    def test_rotation_revocation_and_expiry(self):
        client_id, key = self.store.issue()
        first, _ = self.login(key)
        second, _ = self.login(key)
        new_key = self.store.change(client_id, True)
        self.assertEqual(self.verify(first)[0], 302)
        self.assertEqual(self.verify(second)[0], 302)
        self.assertEqual(self.post("/_gateway/login", urlencode({"key": key}))[0], 401)
        current, _ = self.login(new_key)
        self.assertEqual(self.verify(current)[1]["X-Gateway-Client-ID"], client_id)
        self.store.change(client_id, False)
        self.assertEqual(self.verify(current)[0], 302)
        self.assertEqual(
            self.post("/_gateway/login", urlencode({"key": new_key}))[0], 401
        )
        with self.assertRaises(ValueError):
            self.store.change(client_id, True)
        _, key = self.store.issue()
        session = self.store.login(key, now=100)
        self.assertIsNotNone(
            self.store.authenticate(session, now=100 + auth.SESSION_SECONDS - 1)
        )
        self.assertIsNone(
            self.store.authenticate(session, now=100 + auth.SESSION_SECONDS)
        )

    def test_origin_proxy_and_request_validation(self):
        _, key = self.store.issue()
        body = urlencode({"key": key})
        for origin in ("https://evil.example", "http://gateway.example", "null", ""):
            self.assertEqual(self.post("/_gateway/login", body, Origin=origin)[0], 403)
        self.assertEqual(
            self.request(
                "POST",
                "/_gateway/login",
                body,
                {
                    "X-Forwarded-Proto": "https",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )[0],
            403,
        )
        self.assertEqual(
            self.post("/_gateway/login", body, **{"Content-Type": "text/plain"})[0], 415
        )
        self.assertEqual(self.post("/_gateway/login", "key=a&key=b")[0], 400)
        self.assertEqual(self.post("/_gateway/login", "key=" + "a" * 1024)[0], 400)
        self.assertEqual(self.request("GET", "/_gateway/login", headers={})[0], 403)
        self.assertEqual(
            self.request(
                "GET", "/_gateway/login", headers={"X-Forwarded-Proto": "http"}
            )[0],
            403,
        )
        self.assertEqual(
            self.request(
                "GET", "/_gateway/login", headers={"X-Forwarded-Proto": "https, http"}
            )[0],
            403,
        )
        self.server.proxies = [auth.ipaddress.ip_address("192.0.2.1")]
        self.assertEqual(self.request("GET", "/_gateway/login")[0], 403)
        for value in (
            "http://gateway.example",
            "https://gateway.example/",
            "https://evil@gateway.example",
            "https://gateway.example:443",
        ):
            with self.assertRaises(ValueError):
                auth.origin(value)

    def test_trusted_proxies_require_exact_addresses(self):
        for value in ("127.0.0.1/32", "127.0.0.0/8", "::1/128", "localhost"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                auth.Server(
                    ("127.0.0.1", 0), self.store, "https://gateway.example", [value]
                )
        with auth.Server(
            ("127.0.0.1", 0),
            self.store,
            "https://gateway.example",
            ["127.0.0.1", "192.0.2.1", "::1"],
        ) as server:
            self.assertEqual(len(server.proxies), 3)

    def test_verify_redirect_headers_and_cookie_ambiguity(self):
        _, key = self.store.issue()
        cookie, _ = self.login(key)
        status, headers, _ = self.verify(cookie + "; " + cookie)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "https://gateway.example/_gateway/login")
        self.assertNotIn("X-Gateway-Client-ID", headers)
        self.assertNotIn("X-Gateway-Session-ID", headers)
        status, headers, _ = self.request(
            "GET",
            "/_gateway/verify",
            headers={
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "evil.example",
                "Host": "evil.example",
            },
        )
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "https://gateway.example/_gateway/login")
        status, headers, _ = self.request("GET", "/_gateway/logout")
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "https://gateway.example/_gateway/login")
        self.assertEqual(
            self.request("GET", "/_gateway/login?next=https://evil.example")[0], 404
        )
        self.assertEqual(self.post("/_gateway/logout", "x=y", Cookie=cookie)[0], 400)
        self.assertEqual(
            self.post(
                "/_gateway/logout", "", Origin="https://evil.example", Cookie=cookie
            )[0],
            403,
        )
        self.assertEqual(self.verify(cookie)[0], 200)

    def test_rate_limit_and_invalid_key(self):
        for _ in range(10):
            self.assertEqual(self.post("/_gateway/login", "key=invalid")[0], 401)
        self.assertEqual(self.post("/_gateway/login", "key=invalid")[0], 429)
        self.assertEqual(self.request("GET", "/_gateway/login")[0], 200)
        self.assertEqual(self.request("GET", "/_gateway/verify")[0], 302)

    def test_handler_limit_and_deadline_release_capacity(self):
        self.server.handler_slots = threading.BoundedSemaphore(1)
        self.server.request_deadline = 0.6
        with socket.create_connection(("127.0.0.1", self.server.server_port)) as slow:
            slow.settimeout(2)
            slow.sendall(b"GET /_gateway/login HTTP/1.0\r\nX-Slow: ")
            limit = time.monotonic() + 2
            while self.server.handler_slots.acquire(blocking=False):
                self.server.handler_slots.release()
                self.assertLess(time.monotonic(), limit)
                time.sleep(0.01)
            with socket.create_connection(
                ("127.0.0.1", self.server.server_port), timeout=2
            ) as rejected:
                try:
                    rejected.sendall(b"GET /_gateway/login HTTP/1.0\r\n\r\n")
                    self.assertEqual(rejected.recv(1024), b"")
                except ConnectionResetError:
                    pass
            start = time.monotonic()
            while time.monotonic() - start < 1.5:
                try:
                    slow.sendall(b"x")
                    time.sleep(0.08)
                    if slow.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b"":
                        break
                except BlockingIOError:
                    continue
                except (BrokenPipeError, ConnectionResetError):
                    break
            else:
                self.fail("slow headers did not hit the absolute deadline")
        limit = time.monotonic() + 2
        while not self.server.handler_slots.acquire(blocking=False):
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.01)
        self.server.handler_slots.release()
        self.assertEqual(self.request("GET", "/_gateway/verify")[0], 302)

    def test_slow_and_incomplete_post_bodies_do_not_change_sessions(self):
        _, key = self.store.issue()
        cookie, _ = self.login(key)
        self.server.request_deadline = 0.6
        for path, body in (
            ("/_gateway/login", urlencode({"key": key}).encode()),
            ("/_gateway/logout", b""),
        ):
            with self.subTest(path=path):
                with socket.create_connection(
                    ("127.0.0.1", self.server.server_port), timeout=2
                ) as slow:
                    slow.sendall(
                        (
                            f"POST {path} HTTP/1.0\r\n"
                            "X-Forwarded-Proto: https\r\n"
                            "Origin: https://gateway.example\r\n"
                            "Content-Type: application/x-www-form-urlencoded\r\n"
                            f"Cookie: {cookie}\r\n"
                            f"Content-Length: {len(body) + 1}\r\n\r\n"
                        ).encode()
                    )
                    start = time.monotonic()
                    for byte in body:
                        try:
                            slow.sendall(bytes([byte]))
                            time.sleep(0.04)
                        except (BrokenPipeError, ConnectionResetError):
                            break
                    slow.settimeout(2)
                    try:
                        self.assertEqual(slow.recv(1024), b"")
                    except ConnectionResetError:
                        pass
                    self.assertLess(time.monotonic() - start, 1.5)
                self.assertEqual(self.verify(cookie)[0], 200)
                with sqlite3.connect(self.path) as db:
                    self.assertEqual(
                        db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 1
                    )

    def test_incomplete_valid_login_body_is_not_processed(self):
        _, key = self.store.issue()
        body = urlencode({"key": key}).encode()
        with socket.create_connection(("127.0.0.1", self.server.server_port)) as conn:
            conn.sendall(
                (
                    "POST /_gateway/login HTTP/1.0\r\n"
                    "X-Forwarded-Proto: https\r\n"
                    "Origin: https://gateway.example\r\n"
                    "Content-Type: application/x-www-form-urlencoded\r\n"
                    f"Content-Length: {len(body) + 1}\r\n\r\n"
                ).encode()
                + body
            )
            conn.shutdown(socket.SHUT_WR)
            self.assertEqual(conn.recv(1024), b"")
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0
            )

    def test_verification_remains_available_below_handler_limit(self):
        self.server.handler_slots = threading.BoundedSemaphore(2)
        with socket.create_connection(("127.0.0.1", self.server.server_port)) as slow:
            slow.sendall(
                b"POST /_gateway/login HTTP/1.0\r\n"
                b"X-Forwarded-Proto: https\r\n"
                b"Origin: https://gateway.example\r\n"
                b"Content-Type: application/x-www-form-urlencoded\r\n"
                b"Content-Length: 100\r\n\r\nkey="
            )
            self.assertEqual(self.request("GET", "/_gateway/verify")[0], 302)

    def test_cli_issue_rotate_revoke(self):
        def cli(*args):
            return subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "auth/service.py"),
                    "--db",
                    str(self.path),
                    *args,
                ],
                capture_output=True,
                text=True,
                check=True,
            ).stdout

        output = cli("issue").splitlines()
        client_id, key = output[0].split(": ")[1], output[1].split(": ")[1]
        self.assertIsNotNone(self.store.login(key))
        new_key = cli("rotate", "--", client_id).strip().split(": ")[1]
        self.assertIsNone(self.store.login(key))
        self.assertIsNotNone(self.store.login(new_key))
        cli("revoke", "--", client_id)
        self.assertIsNone(self.store.login(new_key))

        client_id = "-luLqNIS18csNVrZspcYgw"
        key = auth.token()
        with self.store.transaction() as db:
            db.execute(
                "INSERT INTO clients(id, key_hash) VALUES (?, ?)",
                (client_id, auth.verifier(key)),
            )
        session = self.store.login(key)
        self.assertIsNotNone(session)
        new_key = cli("rotate", "--", client_id).strip().split(": ")[1]
        self.assertIsNone(self.store.authenticate(session))
        self.assertIsNone(self.store.login(key))
        self.assertIsNotNone(self.store.login(new_key))
        cli("revoke", "--", client_id)
        self.assertIsNone(self.store.login(new_key))


if __name__ == "__main__":
    unittest.main()
