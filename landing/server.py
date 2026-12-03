"""Serve the test landing page and generate slots.js from the environment."""

from functools import partial
from concurrent.futures import ThreadPoolExecutor
import http.client
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from sessions import (
    ConfigError,
    HOST_PATTERN,
    PATH_PATTERN,
    SessionConfig,
    SlotRegistry,
)

PAGE_ROOT = "/srv/landing"
PUBLIC_URL_PLACEHOLDER = "{{PUBLIC_URL}}"
STATUS_INTERVAL = 5
STATUS_MAX_AGE = 20
MAX_SESSION_BYTES = 1024 * 1024


def occupancy_config(env, config):
    template = env.get("GATEWAY_SLOT_STATUS_ORIGIN", "").strip()
    if not template:
        return {}
    prefix = env.get("GATEWAY_SLOT_STATUS_PATH", "").strip()
    if prefix:
        leftover = re.sub(r"\{(?:account|number)\}", "", prefix)
        if (
            not PATH_PATTERN.fullmatch(prefix)
            or "//" in prefix
            or {".", ".."} & set(prefix.split("/"))
            or "{" in leftover
            or "}" in leftover
        ):
            raise ConfigError("GATEWAY_SLOT_STATUS_PATH must be a valid path template")
    endpoints = {}
    for slot in config.slots:
        origin = (
            template.replace("{deployment}", config.deployment_id)
            .replace("{account}", slot.account)
            .replace("{number}", f"{slot.number:02d}")
        )
        try:
            parsed = urlsplit(origin)
            valid = (
                parsed.scheme in {"http", "https"}
                and re.fullmatch(
                    r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}(?::[0-9]{1,5})?",
                    parsed.netloc,
                )
                and parsed.path in {"", "/"}
                and not parsed.query
                and not parsed.fragment
                and (parsed.port is None or 1 <= parsed.port <= 65535)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ConfigError(
                "GATEWAY_SLOT_STATUS_ORIGIN must expand to HTTP(S) origins"
            )
        path = (
            prefix.replace("{account}", slot.account).replace(
                "{number}", f"{slot.number:02d}"
            )
            if prefix
            else slot.path
        )
        endpoints[slot.account] = (
            origin.rstrip("/") + path.rstrip("/") + "/api/sessions"
        )
    return endpoints


def public_url(env):
    value = env.get("GATEWAY_PUBLIC_URL", "").strip()
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme in {"http", "https"}
            and re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}(?::[0-9]{1,5})?",
                parsed.netloc,
            )
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
            and (parsed.port is None or 1 <= parsed.port <= 65535)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ConfigError("GATEWAY_PUBLIC_URL must be an HTTP(S) origin")
    return f"{parsed.scheme}://{parsed.netloc}"


def render_index(html, base_url):
    # Absolute URLs are required by crawlers; without a configured base the
    # tags that need them are omitted rather than guessed from request headers.
    lines = html.splitlines(keepends=True)
    if base_url:
        return "".join(line.replace(PUBLIC_URL_PLACEHOLDER, base_url) for line in lines)
    return "".join(line for line in lines if PUBLIC_URL_PLACEHOLDER not in line)


def fetch_occupancy(endpoint):
    parsed = urlsplit(endpoint)
    connection_type = (
        http.client.HTTPSConnection
        if parsed.scheme == "https"
        else http.client.HTTPConnection
    )
    connection = connection_type(parsed.hostname, parsed.port, timeout=3)
    try:
        connection.request("GET", parsed.path)
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Selkies sessions request failed")
        data = response.read(MAX_SESSION_BYTES + 1)
        if len(data) > MAX_SESSION_BYTES:
            raise ValueError("Selkies sessions response is too large")
        payload = json.loads(data)
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("sessions"), list)
            or not all(isinstance(item, dict) for item in payload["sessions"])
        ):
            raise ValueError("Invalid Selkies sessions response")
        return bool(payload["sessions"])
    finally:
        connection.close()


class OccupancyMonitor:
    def __init__(self, registry, endpoints):
        self.registry = registry
        self.endpoints = endpoints
        self.values = {}
        self.lock = threading.Lock()

    def observe(self, account):
        try:
            value = fetch_occupancy(self.endpoints[account])
        except (OSError, http.client.HTTPException, ValueError):
            value = None
        with self.lock:
            self.values[account] = (value, time.monotonic())

    def snapshot(self):
        slots = self.registry.snapshot()
        with self.lock:
            now = time.monotonic()
            for slot in slots:
                value, updated = self.values.get(slot["account"], (None, 0))
                slot["in_use"] = value if now - updated <= STATUS_MAX_AGE else None
        return slots

    def run(self):
        with ThreadPoolExecutor(max_workers=min(16, len(self.endpoints))) as pool:
            while True:
                list(pool.map(self.observe, self.endpoints))
                time.sleep(STATUS_INTERVAL)


def query_config(env):
    host = env.get("GATEWAY_QUERY_HOST", "").strip()
    port = env.get("GATEWAY_QUERY_PORT", "").strip()
    if not host and not port:
        return None
    match = HOST_PATTERN.fullmatch(host)
    if not match or match["port"] or len(host) > 253:
        raise ConfigError("GATEWAY_QUERY_HOST must be a DNS name or IPv4 address")
    if not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ConfigError("GATEWAY_QUERY_PORT must be between 1 and 65535")
    return host, int(port)


def fetch_status(host, port):
    result = subprocess.run(
        ["byond-wire", host, str(port), "?status&format=json"],
        capture_output=True,
        check=True,
        timeout=7,
    )
    data = json.loads(result.stdout)
    if not isinstance(data, dict):
        raise ValueError("Invalid status response")
    name = data["map_name"]
    players = data["players"]
    duration = data["round_duration"]
    game_state = data["gamestate"]
    popcap = data.get("popcap")
    if (
        not isinstance(name, str)
        or not name
        or type(players) is not int
        or not 0 <= players <= 2**53 - 1
        or type(duration) not in (int, float)
        or not 0 <= duration <= 2**53 - 1
        or (
            popcap is not None
            and (type(popcap) is not int or not 0 <= popcap <= 2**53 - 1)
        )
        or type(game_state) is not int
        or game_state < 0
    ):
        raise ValueError("Invalid status fields")
    return {
        "online": True,
        "map": name[:200],
        "round_seconds": int(duration) if game_state >= 3 else None,
        "players": players,
        "popcap": popcap,
    }


class StatusMonitor:
    def __init__(self, config):
        self.config = config
        self.value = None
        self.updated = 0
        self.lock = threading.Lock()

    def snapshot(self):
        with self.lock:
            if time.monotonic() - self.updated > STATUS_MAX_AGE:
                return {"online": None}
            return self.value or {"online": None}

    def run(self):
        while True:
            try:
                value = fetch_status(*self.config)
            except Exception:
                value = None
            with self.lock:
                self.value = value
                self.updated = time.monotonic()
            time.sleep(STATUS_INTERVAL)


def build_slots(env):
    return SlotRegistry(SessionConfig.from_env(env)).snapshot()


def render_slots(slots, auth_enabled=False):
    data = json.dumps(slots, indent=2).replace("<", "\\u003c")
    return (
        "// Generated from configured slots and server-side lifecycle state.\n"
        f"window.GATEWAY_AUTH_ENABLED = {json.dumps(auth_enabled)};\n"
        f"window.GATEWAY_SLOTS = {data};\n"
    ).encode()


class LandingHandler(SimpleHTTPRequestHandler):
    slot_registry = None
    status_monitor = None
    occupancy_monitor = None
    auth_enabled = False
    public_base_url = ""

    def send_head(self):
        path = self.path.split("?", 1)[0]
        if path in {"/", "/index.html"}:
            data = render_index(
                (Path(self.directory) / "index.html").read_text(encoding="utf-8"),
                self.public_base_url,
            ).encode()
            content_type = "text/html; charset=utf-8"
        elif path == "/status.json":
            data = json.dumps(
                self.status_monitor.snapshot()
                if self.status_monitor
                else {"online": None}
            ).encode()
            content_type = "application/json; charset=utf-8"
        elif path in {"/slots.js", "/slots.json"}:
            slots = (
                self.occupancy_monitor.snapshot()
                if self.occupancy_monitor
                else [
                    {**slot, "in_use": None} for slot in self.slot_registry.snapshot()
                ]
            )
            data = (
                render_slots(slots, self.auth_enabled)
                if path == "/slots.js"
                else json.dumps(slots).encode()
            )
            content_type = (
                "text/javascript; charset=utf-8"
                if path == "/slots.js"
                else "application/json; charset=utf-8"
            )
        else:
            return super().send_head()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        return io.BytesIO(data)


def main():
    try:
        registry = SlotRegistry(SessionConfig.from_env(os.environ))
        config = query_config(os.environ)
        endpoints = occupancy_config(os.environ, registry.config)
        base_url = public_url(os.environ)
    except ConfigError as error:
        print(f"Invalid landing configuration: {error}", file=sys.stderr)
        return 2
    LandingHandler.slot_registry = registry
    LandingHandler.public_base_url = base_url
    LandingHandler.auth_enabled = (
        os.environ.get("GATEWAY_CLIENT_AUTH", "false") == "true"
    )
    LandingHandler.occupancy_monitor = OccupancyMonitor(registry, endpoints)
    if endpoints:
        threading.Thread(
            target=LandingHandler.occupancy_monitor.run, daemon=True
        ).start()
    if config:
        LandingHandler.status_monitor = StatusMonitor(config)
        threading.Thread(target=LandingHandler.status_monitor.run, daemon=True).start()
    for slot in registry.snapshot():
        print(f"Slot {slot['account']}: {slot['url']} (status unknown)", flush=True)
    handler = partial(LandingHandler, directory=PAGE_ROOT)
    ThreadingHTTPServer(("0.0.0.0", 8000), handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
