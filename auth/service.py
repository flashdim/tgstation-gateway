#!/usr/bin/env python3
"""Optional key-to-session authentication service."""

import argparse
import base64
from contextlib import contextmanager
import hashlib
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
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

    def live_sessions(self, now=None):
        now = int(time.time()) if now is None else now
        with self.transaction() as db:
            return {
                row[0]
                for row in db.execute(
                    """SELECT sessions.id FROM sessions
                       JOIN clients ON clients.id=sessions.client_id
                       WHERE sessions.expires>? AND clients.revoked=0""",
                    (now,),
                )
            }


class OwnershipUnavailable(Exception):
    pass


class OwnershipConflict(Exception):
    pass


class Unauthenticated(Exception):
    pass


class Ownership:
    """In-process decisions; only a trusted integration may confirm fencing."""

    def __init__(self, store, slots):
        if not slots or any(
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,26}", name)
            or not isinstance(path, str)
            or not re.fullmatch(r"/[A-Za-z0-9._~/-]*", path)
            or "//" in path
            or {".", ".."} & set(path.split("/"))
            for name, path in slots.items()
        ):
            raise ValueError("invalid configured slots")
        if len(set(slots.values())) != len(slots):
            raise ValueError("slot paths must be unique")
        self.store = store
        self.slots = dict(slots)
        self.epoch = token(16)
        self.lock = threading.Lock()
        self.records = {
            name: {"state": "quarantined", "owner": None, "generation": None}
            for name in slots
        }
        self.grants = {}

    def _identity(self, session):
        try:
            identity = self.store.authenticate(session)
        except (sqlite3.Error, OSError) as exc:
            raise OwnershipUnavailable from exc
        if identity is None:
            raise Unauthenticated
        if (
            not isinstance(identity, tuple)
            or len(identity) != 2
            or any(
                not isinstance(value, str) or not ID_RE.fullmatch(value)
                for value in identity
            )
        ):
            raise OwnershipUnavailable
        return identity

    @contextmanager
    def _locked(self, deadline):
        if deadline is None:
            acquired = self.lock.acquire()
        else:
            remaining = deadline - time.monotonic()
            acquired = remaining > 0 and self.lock.acquire(timeout=remaining)
        if not acquired:
            raise TimeoutError
        try:
            yield
        finally:
            self.lock.release()

    @staticmethod
    def _check_deadline(deadline):
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError

    def _slot(self, slot):
        if not isinstance(slot, str) or slot not in self.slots:
            raise KeyError(slot)
        record = self.records.get(slot)
        if (
            not isinstance(record, dict)
            or set(record) != {"state", "owner", "generation"}
            or record.get("state") not in {"free", "owned", "quarantined"}
            or (
                record["state"] == "free"
                and (record["owner"] is not None or record["generation"] is not None)
            )
            or (
                record["state"] == "owned"
                and (
                    not isinstance(record["owner"], str)
                    or not ID_RE.fullmatch(record["owner"])
                    or not isinstance(record["generation"], str)
                    or not ID_RE.fullmatch(record["generation"])
                )
            )
            or (
                record["state"] == "quarantined"
                and not (
                    (record["owner"] is None and record["generation"] is None)
                    or (
                        isinstance(record["owner"], str)
                        and ID_RE.fullmatch(record["owner"])
                        and isinstance(record["generation"], str)
                        and ID_RE.fullmatch(record["generation"])
                    )
                )
            )
        ):
            raise OwnershipUnavailable
        return record

    def fenced_restart(self, epoch):
        """Call only after every prior transport and grant has been fenced."""
        with self.lock:
            if epoch != self.epoch or any(
                self._slot(name)["state"] != "quarantined"
                or self.records[name]["generation"] is not None
                for name in self.slots
            ):
                raise OwnershipConflict
            for record in self.records.values():
                record["state"] = "free"

    def boundary_restart(self):
        """Invalidate all decisions before fencing a restarted stream boundary."""
        with self.lock:
            for name in self.slots:
                self._slot(name)
            self.epoch = token(16)
            self.grants.clear()
            for record in self.records.values():
                record.update(state="quarantined", owner=None, generation=None)
            return self.epoch

    def view(self, session):
        with self.lock:
            client, _ = self._identity(session)
            result = {}
            for name in self.slots:
                record = self._slot(name)
                result[name] = (
                    "unknown"
                    if record["state"] == "quarantined"
                    else "free"
                    if record["state"] == "free"
                    else "yours"
                    if record["owner"] == client
                    else "occupied"
                )
            return result

    def join(self, slot, session, intent, deadline=None):
        if intent not in ("play", "watch"):
            raise ValueError("invalid intent")
        with self._locked(deadline):
            client, session_id = self._identity(session)
            self._check_deadline(deadline)
            try:
                live_sessions = self.store.live_sessions()
            except (sqlite3.Error, OSError) as exc:
                raise OwnershipUnavailable from exc
            self._check_deadline(deadline)
            self.grants = {
                key: value
                for key, value in self.grants.items()
                if isinstance(key, tuple) and len(key) == 2 and key[1] in live_sessions
            }
            record = self._slot(slot)
            if record["state"] == "quarantined":
                raise OwnershipUnavailable
            if record["state"] == "free":
                if intent == "watch":
                    raise OwnershipConflict
                for name in self.slots:
                    other = self._slot(name)
                    if other["state"] == "quarantined" and other["owner"] in (
                        None,
                        client,
                    ):
                        raise OwnershipUnavailable
                    if other["owner"] == client:
                        raise OwnershipConflict
                generation = token(16)
                role = "controller"
            else:
                generation = record["generation"]
                role = "controller" if record["owner"] == client else "viewer"
            self._check_deadline(deadline)
            if record["state"] == "free":
                record.update(state="owned", owner=client, generation=generation)
            self.grants[(slot, session_id)] = (role, generation)
            return {"role": role, "stream_path": self.slots[slot]}

    def release(self, slot, session, deadline=None):
        with self._locked(deadline):
            client, _ = self._identity(session)
            self._check_deadline(deadline)
            record = self._slot(slot)
            if record["state"] == "quarantined":
                raise OwnershipUnavailable
            if record["state"] != "owned" or record["owner"] != client:
                raise PermissionError
            self._check_deadline(deadline)
            self._quarantine(slot, record)
            return record["generation"]

    def _quarantine(self, slot, record):
        record["state"] = "quarantined"
        self.grants = {
            key: value for key, value in self.grants.items() if key[0] != slot
        }

    def lease(self, slot):
        """Return the current lease to trusted presence/revocation code."""
        with self.lock:
            record = self._slot(slot)
            if record["state"] != "owned":
                raise OwnershipUnavailable
            return self.epoch, record["generation"], record["owner"]

    def quarantine(self, slot, epoch, generation):
        """Let trusted presence/revocation code fence an exact current lease."""
        with self.lock:
            record = self._slot(slot)
            if (
                epoch != self.epoch
                or record["state"] != "owned"
                or generation != record["generation"]
            ):
                raise OwnershipConflict
            self._quarantine(slot, record)

    def pending_fences(self):
        """Return quarantined generations to the trusted fencing integration."""
        with self.lock:
            return {
                name: record["generation"]
                for name in self.slots
                if (record := self._slot(name))["state"] == "quarantined"
            }

    def fenced_release(self, slot, generation):
        """Call only after the generation's streams and grants are fenced."""
        with self.lock:
            record = self._slot(slot)
            if (
                record["state"] != "quarantined"
                or generation is None
                or record["generation"] != generation
            ):
                raise OwnershipConflict
            record.update(state="free", owner=None, generation=None)

    def grant(self, slot, session):
        """Read a current grant for a trusted streaming integration."""
        with self.lock:
            client, session_id = self._identity(session)
            record = self._slot(slot)
            grant = self.grants.get((slot, session_id))
            if (
                record["state"] != "owned"
                or grant is None
                or not isinstance(grant, tuple)
                or len(grant) != 2
                or grant[0] not in {"controller", "viewer"}
                or grant[1] != record["generation"]
                or (grant[0] == "controller") != (record["owner"] == client)
            ):
                raise PermissionError
            return self.epoch, grant[1], grant[0]


class ControllerPresence:
    """Track only confirmed controller transports and fence before releasing."""

    connect_grace = 30
    heartbeat_timeout = 15
    poll_interval = 5

    def __init__(self, ownership, boundary, clock=time.monotonic):
        self.ownership = ownership
        self.boundary = boundary
        self.clock = clock
        self.lock = threading.RLock()
        self.leases = {}

    def _time(self, now):
        return self.clock() if now is None else now

    def _lease(self, slot, epoch, generation):
        current_epoch, current_generation, _ = self.ownership.lease(slot)
        if (epoch, generation) != (current_epoch, current_generation):
            raise OwnershipConflict

    def claim_started(self, slot, now=None):
        with self.lock:
            epoch, generation, _ = self.ownership.lease(slot)
            current = self.leases.get(slot)
            if current and (current["epoch"], current["generation"]) == (
                epoch,
                generation,
            ):
                return
            self.leases[slot] = {
                "epoch": epoch,
                "generation": generation,
                "connections": {},
                "deadline": self._time(now) + self.connect_grace,
            }

    def controller_connected(
        self, slot, epoch, generation, connection_id, role, confirmed, now=None
    ):
        if role != "controller" or confirmed is not True:
            raise PermissionError
        if not isinstance(connection_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,128}", connection_id
        ):
            raise ValueError("invalid connection ID")
        with self.lock:
            self._lease(slot, epoch, generation)
            tracked = self.leases.get(slot)
            if tracked is None or (
                tracked["epoch"],
                tracked["generation"],
            ) != (epoch, generation):
                raise OwnershipConflict
            now = self._time(now)
            self._sweep_slot(slot, tracked, now)
            if slot not in self.leases:
                raise OwnershipConflict
            tracked = self.leases[slot]
            if tracked["deadline"] is not None and now >= tracked["deadline"]:
                self._fence_and_release(slot, tracked)
                raise OwnershipConflict
            if connection_id in tracked["connections"]:
                raise OwnershipConflict
            tracked["connections"][connection_id] = now
            tracked["deadline"] = None

    def heartbeat(self, slot, epoch, generation, connection_id, now=None):
        with self.lock:
            self._lease(slot, epoch, generation)
            tracked = self.leases.get(slot)
            if tracked is None or (
                tracked["epoch"],
                tracked["generation"],
            ) != (epoch, generation):
                raise OwnershipConflict
            now = self._time(now)
            self._sweep_slot(slot, tracked, now)
            if slot not in self.leases:
                raise OwnershipConflict
            tracked = self.leases[slot]
            if connection_id not in tracked["connections"]:
                raise KeyError(connection_id)
            tracked["connections"][connection_id] = now

    def disconnected(self, slot, epoch, generation, connection_id, role, now=None):
        if role != "controller":
            return False
        with self.lock:
            self._lease(slot, epoch, generation)
            tracked = self.leases.get(slot)
            if tracked is None or (
                tracked["epoch"],
                tracked["generation"],
            ) != (epoch, generation):
                return False
            removed = tracked["connections"].pop(connection_id, None)
            if removed is not None and not tracked["connections"]:
                tracked["deadline"] = self._time(now) + self.connect_grace
            return removed is not None

    def _fence_and_release(self, slot, tracked):
        generation = tracked["generation"]
        try:
            pending = self.ownership.pending_fences().get(slot, ...)
        except Exception:
            return False
        if pending is ...:
            try:
                self.ownership.quarantine(slot, tracked["epoch"], generation)
            except OwnershipConflict:
                self.leases.pop(slot, None)
                return False
        elif pending != generation:
            return False
        try:
            if self.boundary.fence_generation(slot, generation) is not True:
                return False
            self.ownership.fenced_release(slot, generation)
        except Exception:
            return False
        self.leases.pop(slot, None)
        return True

    def _sweep_slot(self, slot, tracked, now):
        stale = [
            last_seen + self.heartbeat_timeout
            for last_seen in tracked["connections"].values()
            if now - last_seen >= self.heartbeat_timeout
        ]
        if stale:
            tracked["connections"] = {
                connection_id: last_seen
                for connection_id, last_seen in tracked["connections"].items()
                if now - last_seen < self.heartbeat_timeout
            }
            if not tracked["connections"]:
                tracked["deadline"] = max(stale) + self.connect_grace
        if tracked["deadline"] is not None and now >= tracked["deadline"]:
            self._fence_and_release(slot, tracked)

    def sweep(self, now=None):
        now = self._time(now)
        with self.lock:
            try:
                pending = self.ownership.pending_fences()
            except Exception:
                return
            for slot, tracked in list(self.leases.items()):
                if pending.get(slot, ...) == tracked["generation"]:
                    self._fence_and_release(slot, tracked)
            for slot in self.ownership.slots:
                try:
                    epoch, generation, _ = self.ownership.lease(slot)
                except OwnershipUnavailable:
                    continue
                tracked = self.leases.get(slot)
                if tracked is None or (
                    tracked["epoch"],
                    tracked["generation"],
                ) != (epoch, generation):
                    tracked = {
                        "epoch": epoch,
                        "generation": generation,
                        "connections": {},
                        "deadline": now + self.connect_grace,
                    }
                    self.leases[slot] = tracked
                self._sweep_slot(slot, tracked, now)

    def release(self, slot, session, deadline=None):
        with self.lock:
            generation = self.ownership.release(slot, session, deadline)
            epoch = self.ownership.epoch
            tracked = self.leases.setdefault(
                slot,
                {
                    "epoch": epoch,
                    "generation": generation,
                    "connections": {},
                    "deadline": None,
                },
            )
            if tracked["generation"] != generation:
                raise OwnershipConflict
            return self._fence_and_release(slot, tracked)

    def recover(self):
        with self.lock:
            epoch = self.ownership.epoch
            try:
                if self.boundary.fence_all(epoch) is not True:
                    return False
                self.ownership.fenced_restart(epoch)
            except Exception:
                return False
            self.leases.clear()
            return True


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

    def __init__(
        self,
        address,
        store,
        public_origin,
        proxies,
        limiter=None,
        ownership=None,
        presence=None,
    ):
        self.store = store
        self.ownership = ownership
        self.presence = presence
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
        if not any(name.lower() == "content-type" for name, _ in headers):
            self.send_header("Content-Type", "text/html; charset=utf-8")
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def ownership_response(self, operation, slot=None, intent=None):
        authority = self.server.ownership
        if authority is None:
            return self.respond(503)
        try:
            if operation == "view":
                result = authority.view(self.session())
            elif operation == "join":
                if self.server.presence is not None:
                    self.server.presence.sweep()
                result = authority.join(slot, self.session(), intent, self.deadline)
                if self.server.presence is not None and result["role"] == "controller":
                    self.server.presence.claim_started(slot)
            elif self.server.presence is None:
                authority.release(slot, self.session(), self.deadline)
                raise OwnershipUnavailable
            else:
                if not self.server.presence.release(
                    slot, self.session(), self.deadline
                ):
                    raise OwnershipUnavailable
                result = {}
        except Unauthenticated:
            return self.respond(401)
        except PermissionError:
            return self.respond(403)
        except KeyError:
            return self.respond(404)
        except OwnershipConflict:
            return self.respond(409)
        except TimeoutError:
            self.close_connection = True
            return
        except (OwnershipUnavailable, sqlite3.Error, OSError):
            return self.respond(503)
        except ValueError:
            return self.respond(400)
        return self.respond(
            200,
            json.dumps(result).encode(),
            (("Content-Type", "application/json; charset=utf-8"),),
        )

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
        if self.path == "/_gateway/ownership":
            return self.ownership_response("view")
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
        match = re.fullmatch(r"/slots/([A-Za-z0-9_-]{1,26})/(join|release)", self.path)
        if match:
            if self.headers.get_all("Origin") != [self.server.public_origin]:
                return self.respond(403)
            if self.headers.get_all("Content-Type") != ["application/json"]:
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
                fields = json.loads(body)
            except (ValueError, UnicodeDecodeError):
                return self.respond(400)
            action = match[2]
            if action == "join":
                if (
                    not isinstance(fields, dict)
                    or set(fields) != {"intent"}
                    or fields["intent"] not in ("play", "watch")
                ):
                    return self.respond(400)
                return self.ownership_response(action, match[1], fields["intent"])
            if fields != {}:
                return self.respond(400)
            return self.ownership_response(action, match[1])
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
