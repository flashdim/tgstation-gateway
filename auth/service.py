#!/usr/bin/env python3
"""Optional key-to-session authentication service."""

import argparse
import base64
from contextlib import contextmanager
import hashlib
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import os
import re
import secrets
import socket
import sqlite3
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit


COOKIE = "__Host-gateway_session"
SESSION_SECONDS = 24 * 60 * 60
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}\Z")
ID_RE = re.compile(r"[A-Za-z0-9_-]{22}\Z")
MAX_BODY = 1024


def token(size=32):
    return base64.urlsafe_b64encode(secrets.token_bytes(size)).rstrip(b"=").decode()


def verifier(value):
    return hashlib.sha256(value.encode("ascii")).digest()


def origin(value):
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid origin port") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or port == 443
        or parsed.netloc != parsed.hostname + (f":{port}" if port else "")
    ):
        raise ValueError("origin must be a canonical https origin (no path)")
    return value


class Store:
    def __init__(self, path):
        self.path = path
        # Also protects SQLite journals on first creation.
        os.umask(0o077)
        with self.transaction() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS clients (
                    id TEXT PRIMARY KEY, key_hash BLOB UNIQUE NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash BLOB PRIMARY KEY, id TEXT UNIQUE NOT NULL,
                    client_id TEXT NOT NULL REFERENCES clients(id),
                    expires INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_client ON sessions(client_id);
                """
            )

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def transaction(self):
        db = self.connect()
        try:
            with db:
                yield db
        finally:
            db.close()

    def issue(self):
        client_id, key = token(16), token()
        with self.transaction() as db:
            db.execute(
                "INSERT INTO clients(id, key_hash) VALUES (?, ?)",
                (client_id, verifier(key)),
            )
        return client_id, key

    def change(self, client_id, rotate):
        if not ID_RE.fullmatch(client_id):
            raise ValueError("invalid client ID")
        key = token() if rotate else None
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT revoked FROM clients WHERE id=?", (client_id,)
            ).fetchone()
            if row is None or row[0]:
                raise ValueError("client not found or revoked")
            if rotate:
                db.execute(
                    "UPDATE clients SET key_hash=? WHERE id=?",
                    (verifier(key), client_id),
                )
            else:
                db.execute("UPDATE clients SET revoked=1 WHERE id=?", (client_id,))
            db.execute("DELETE FROM sessions WHERE client_id=?", (client_id,))
        return key

    def login(self, key, now=None):
        if not TOKEN_RE.fullmatch(key):
            return None
        now = int(time.time()) if now is None else now
        session, session_id = token(), token(16)
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
            row = db.execute(
                "SELECT id FROM clients WHERE key_hash=? AND revoked=0",
                (verifier(key),),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                "INSERT INTO sessions(token_hash, id, client_id, expires) VALUES (?, ?, ?, ?)",
                (verifier(session), session_id, row[0], now + SESSION_SECONDS),
            )
        return session

    def authenticate(self, session, now=None):
        if not session or not TOKEN_RE.fullmatch(session):
            return None
        now = int(time.time()) if now is None else now
        with self.transaction() as db:
            return db.execute(
                """SELECT clients.id, sessions.id FROM sessions
                   JOIN clients ON clients.id=sessions.client_id
                   WHERE sessions.token_hash=? AND sessions.expires>? AND clients.revoked=0""",
                (verifier(session), now),
            ).fetchone()

    def logout(self, session):
        if session and TOKEN_RE.fullmatch(session):
            with self.transaction() as db:
                db.execute(
                    "DELETE FROM sessions WHERE token_hash=?", (verifier(session),)
                )


class Limiter:
    """A bounded global login limit; deliberately does not trust client IP headers."""

    def __init__(self, count=10, period=60):
        self.count, self.period = count, period
        self.attempts = []
        self.lock = threading.Lock()

    def allow(self):
        now = time.monotonic()
        with self.lock:
            self.attempts = [x for x in self.attempts if x > now - self.period]
            if len(self.attempts) >= self.count:
                return False
            self.attempts.append(now)
            return True


class Server(ThreadingHTTPServer):
    daemon_threads = True
    max_handlers = 32
    request_deadline = 10

    def __init__(self, address, store, public_origin, proxies, limiter=None):
        self.store = store
        self.public_origin = origin(public_origin)
        self.proxies = [ipaddress.ip_address(x) for x in proxies]
        if not self.proxies:
            raise ValueError("at least one trusted proxy address is required")
        self.limiter = limiter or Limiter()
        self.handler_slots = threading.BoundedSemaphore(self.max_handlers)
        super().__init__(address, Handler)

    def process_request(self, request, client_address):
        if not self.handler_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.handler_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.handler_slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "GatewayAuth"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(10)
        self.deadline = time.monotonic() + self.server.request_deadline
        self.deadline_timer = threading.Timer(
            self.server.request_deadline, self.expire_connection
        )
        self.deadline_timer.daemon = True
        self.deadline_timer.start()

    def expire_connection(self):
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def finish(self):
        try:
            super().finish()
        finally:
            self.deadline_timer.cancel()

    def handle(self):
        try:
            super().handle()
        except (ConnectionError, TimeoutError):
            pass

    def log_message(self, format, *args):
        pass

    def respond(self, status, body=b"", headers=()):
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
        )
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def trusted_tls(self):
        peer = ipaddress.ip_address(self.client_address[0])
        return peer in self.server.proxies and self.headers.get_all(
            "X-Forwarded-Proto"
        ) == ["https"]

    def session(self):
        headers = self.headers.get_all("Cookie", [])
        if len(headers) != 1:
            return None
        try:
            # Reject duplicate cookie names rather than allowing parser ambiguity.
            if (
                sum(
                    part.strip().split("=", 1)[0] == COOKIE
                    for part in headers[0].split(";")
                )
                != 1
            ):
                return None
            parsed = cookies.SimpleCookie()
            parsed.load(headers[0])
            return parsed[COOKIE].value if COOKIE in parsed else None
        except cookies.CookieError:
            return None

    def do_GET(self):
        if time.monotonic() >= self.deadline:
            self.close_connection = True
            return
        if not self.trusted_tls():
            return self.respond(403)
        if self.path == "/_gateway/verify":
            identity = self.server.store.authenticate(self.session())
            if identity is None:
                return self.respond(
                    302,
                    headers=(
                        ("Location", self.server.public_origin + "/_gateway/login"),
                    ),
                )
            return self.respond(
                200,
                headers=(
                    ("X-Gateway-Client-ID", identity[0]),
                    ("X-Gateway-Session-ID", identity[1]),
                ),
            )
        if self.path == "/_gateway/login":
            return self.respond(
                200,
                b"<!doctype html><title>Sign in</title><h1>Sign in</h1>"
                b'<form method="post" action="/_gateway/login"><label>Key '
                b'<input name="key" type="password" autocomplete="current-password" required>'
                b"</label><button>Sign in</button></form>",
            )
        if self.path == "/_gateway/logout":
            if self.server.store.authenticate(self.session()) is None:
                return self.respond(
                    302,
                    headers=(
                        ("Location", self.server.public_origin + "/_gateway/login"),
                    ),
                )
            return self.respond(
                200,
                b"<!doctype html><title>Sign out</title><h1>Sign out</h1>"
                b'<form method="post" action="/_gateway/logout">'
                b"<button>Sign out</button></form>",
            )
        self.respond(404)

    def do_POST(self):
        if time.monotonic() >= self.deadline:
            self.close_connection = True
            return
        if not self.trusted_tls():
            return self.respond(403)
        if self.path not in ("/_gateway/login", "/_gateway/logout"):
            return self.respond(404)
        if self.headers.get_all("Origin") != [self.server.public_origin]:
            return self.respond(403)
        if self.headers.get_all("Content-Type") != [
            "application/x-www-form-urlencoded"
        ]:
            return self.respond(415)
        lengths = self.headers.get_all("Content-Length", [])
        if (
            len(lengths) != 1
            or not re.fullmatch(r"[0-9]{1,4}", lengths[0])
            or int(lengths[0]) > MAX_BODY
            or self.headers.get("Transfer-Encoding") is not None
        ):
            self.close_connection = True
            return self.respond(400)
        length = int(lengths[0])
        body = self.rfile.read(length)
        if len(body) != length or time.monotonic() >= self.deadline:
            self.close_connection = True
            return
        try:
            fields = parse_qs(
                body.decode("ascii"), strict_parsing=True, max_num_fields=4
            )
        except (ValueError, UnicodeDecodeError):
            return self.respond(400)
        if self.path == "/_gateway/logout":
            if fields:
                return self.respond(400)
            self.server.store.logout(self.session())
            return self.respond(
                200,
                b"Signed out.",
                (
                    (
                        "Set-Cookie",
                        f"{COOKIE}=; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=0",
                    ),
                ),
            )
        if not self.server.limiter.allow():
            return self.respond(429, b"Try again later.", (("Retry-After", "60"),))
        if set(fields) != {"key"} or len(fields["key"]) != 1:
            return self.respond(400)
        session = self.server.store.login(fields["key"][0])
        if session is None:
            return self.respond(401, b"Invalid key.")
        return self.respond(
            200,
            b'Signed in. <a href="/">Continue</a>',
            (
                (
                    "Set-Cookie",
                    f"{COOKIE}={session}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age={SESSION_SECONDS}",
                ),
            ),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=os.environ.get("AUTH_DB", "/data/auth.db"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("issue")
    for action in ("rotate", "revoke"):
        commands.add_parser(action).add_argument("client_id")
    serve = commands.add_parser("serve")
    serve.add_argument(
        "--origin",
        default=os.environ.get("AUTH_ORIGIN"),
        required=not os.environ.get("AUTH_ORIGIN"),
    )
    serve.add_argument("--trusted-proxy", action="append", default=[])
    serve.add_argument("--listen", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    try:
        store = Store(args.db)
        if args.command == "issue":
            client_id, key = store.issue()
            print(f"Client ID: {client_id}\nKey: {key}")
        elif args.command == "rotate":
            print(f"Key: {store.change(args.client_id, True)}")
        elif args.command == "revoke":
            store.change(args.client_id, False)
            print("Revoked.")
        else:
            with Server(
                (args.listen, args.port), store, args.origin, args.trusted_proxy
            ) as server:
                server.serve_forever()
    except (ValueError, sqlite3.Error, OSError) as exc:
        print(f"auth: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
