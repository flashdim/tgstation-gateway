from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest import mock
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "landing"))
import server  # noqa: E402


class OccupancyTest(unittest.TestCase):
    def setUp(self):
        self.config = server.SessionConfig.from_env(
            {
                "GATEWAY_SLOT_COUNT": "3",
                "GATEWAY_SLOT_PATH": "/{account}/",
                "GATEWAY_DEPLOYMENT_ID": "test",
            }
        )
        self.registry = server.SlotRegistry(self.config)

    def test_config_expands_every_slot_and_preserves_prefixes(self):
        endpoints = server.occupancy_config(
            {"GATEWAY_SLOT_STATUS_ORIGIN": "http://{deployment}-player{number}:8080"},
            self.config,
        )
        self.assertEqual(
            endpoints,
            {
                f"LGplayer{n:02}": f"http://test-player{n:02}:8080/LGplayer{n:02}/api/sessions"
                for n in range(1, 4)
            },
        )
        self.assertEqual(server.occupancy_config({}, self.config), {})
        docker_config = server.SessionConfig.from_env(
            {"GATEWAY_DEPLOYMENT_ID": "my_gateway"}
        )
        self.assertEqual(
            server.occupancy_config(
                {
                    "GATEWAY_SLOT_STATUS_ORIGIN": "http://{deployment}-player{number}:8080"
                },
                docker_config,
            ),
            {"LGplayer01": "http://my_gateway-player01:8080/api/sessions"},
        )
        root = server.SessionConfig.from_env({})
        self.assertEqual(
            server.occupancy_config(
                {"GATEWAY_SLOT_STATUS_ORIGIN": "http://player:8080/"}, root
            ),
            {"LGplayer01": "http://player:8080/api/sessions"},
        )

    def test_invalid_origins_are_rejected(self):
        for origin in (
            "file:///tmp/status",
            "http://user@player",
            "http://player/path",
            "http://player?url=http://other",
            "http://player#fragment",
            "http://{unknown}",
            "http://player:70000",
            "http://player:0",
            "http://bad host",
            "http://player:",
        ):
            with self.subTest(origin=origin), self.assertRaises(server.ConfigError):
                server.occupancy_config(
                    {"GATEWAY_SLOT_STATUS_ORIGIN": origin}, self.config
                )

    def test_independent_status_paths(self):
        for prefix, paths in (
            ("/", ["/api/sessions"] * 3),
            (
                "/backend/{number}/{account}/",
                [f"/backend/{n:02}/LGplayer{n:02}/api/sessions" for n in range(1, 4)],
            ),
            ("", [f"/LGplayer{n:02}/api/sessions" for n in range(1, 4)]),
        ):
            with self.subTest(prefix=prefix):
                endpoints = server.occupancy_config(
                    {
                        "GATEWAY_SLOT_STATUS_ORIGIN": "http://player:8080",
                        "GATEWAY_SLOT_STATUS_PATH": prefix,
                    },
                    self.config,
                )
                self.assertEqual(
                    list(endpoints.values()),
                    [f"http://player:8080{path}" for path in paths],
                )
        for prefix in (
            "relative",
            "//host",
            "/../",
            "/./",
            "/bad?x=1",
            "/{unknown}/",
            "/{account",
        ):
            with self.subTest(prefix=prefix), self.assertRaises(server.ConfigError):
                server.occupancy_config(
                    {
                        "GATEWAY_SLOT_STATUS_ORIGIN": "http://player:8080",
                        "GATEWAY_SLOT_STATUS_PATH": prefix,
                    },
                    self.config,
                )

    def test_prefixed_public_slot_polls_root_backend(self):
        requests = []

        class Player(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.send_response(200 if self.path == "/api/sessions" else 404)
                self.end_headers()
                self.wfile.write(b'{"sessions": []}')

            def log_message(self, *args):
                pass

        config = server.SessionConfig.from_env({"GATEWAY_SLOT_PATH": "/player/"})
        with ThreadingHTTPServer(("127.0.0.1", 0), Player) as player:
            thread = threading.Thread(target=player.serve_forever)
            thread.start()
            try:
                endpoints = server.occupancy_config(
                    {
                        "GATEWAY_SLOT_STATUS_ORIGIN": f"http://127.0.0.1:{player.server_port}",
                        "GATEWAY_SLOT_STATUS_PATH": "/",
                    },
                    config,
                )
                monitor = server.OccupancyMonitor(
                    server.SlotRegistry(config), endpoints
                )
                monitor.observe("LGplayer01")
                self.assertEqual(requests, ["/api/sessions"])
                self.assertIs(monitor.snapshot()[0]["in_use"], False)
                self.assertTrue(monitor.snapshot()[0]["url"].endswith("/player/"))
            finally:
                player.shutdown()
                thread.join(timeout=5)

    def test_fetch_validates_response_and_closes_connection(self):
        for payload, expected in (
            ({"sessions": []}, False),
            ({"sessions": [{}]}, True),
        ):
            with self.subTest(payload=payload):
                response = mock.Mock(status=200)
                response.read.return_value = json.dumps(payload).encode()
                with mock.patch.object(server.http.client, "HTTPConnection") as factory:
                    connection = factory.return_value
                    connection.getresponse.return_value = response
                    self.assertIs(
                        server.fetch_occupancy("http://player:8080/slot/api/sessions"),
                        expected,
                    )
                    factory.assert_called_once_with("player", 8080, timeout=3)
                    connection.request.assert_called_once_with(
                        "GET", "/slot/api/sessions"
                    )
                    connection.close.assert_called_once()
        for status, data in (
            (302, b'{"sessions": []}'),
            (401, b'{"sessions": []}'),
            (200, b"not JSON"),
            (200, b"[]"),
            (200, b'{"sessions": null}'),
            (200, b'{"sessions": ["identity"]}'),
            (200, b"x" * (server.MAX_SESSION_BYTES + 1)),
        ):
            with self.subTest(status=status, size=len(data)):
                with mock.patch.object(server.http.client, "HTTPConnection") as factory:
                    factory.return_value.getresponse.return_value = mock.Mock(
                        status=status, read=mock.Mock(return_value=data)
                    )
                    with self.assertRaises(ValueError):
                        server.fetch_occupancy("http://player/api/sessions")
                    factory.return_value.close.assert_called_once()

    def test_failures_and_stale_data_never_report_open(self):
        monitor = server.OccupancyMonitor(
            self.registry, {"LGplayer01": "http://player/api/sessions"}
        )
        self.assertTrue(all(slot["in_use"] is None for slot in monitor.snapshot()))
        with (
            mock.patch.object(server, "fetch_occupancy", return_value=False),
            mock.patch.object(server.time, "monotonic", return_value=100),
        ):
            monitor.observe("LGplayer01")
            self.assertIs(monitor.snapshot()[0]["in_use"], False)
        with mock.patch.object(server.time, "monotonic", return_value=121):
            self.assertIsNone(monitor.snapshot()[0]["in_use"])
        for error in (TimeoutError(), http.client.HTTPException(), ValueError()):
            with mock.patch.object(server, "fetch_occupancy", side_effect=error):
                monitor.observe("LGplayer01")
            self.assertIsNone(monitor.snapshot()[0]["in_use"])

    def test_live_http_connect_disconnect_and_slot_isolation(self):
        payloads = {
            "/LGplayer01/api/sessions": {"sessions": [{"private": "must-not-leak"}]},
            "/LGplayer02/api/sessions": {"sessions": []},
            "/LGplayer03/api/sessions": None,
        }

        class Player(BaseHTTPRequestHandler):
            def do_GET(self):
                payload = payloads[self.path]
                self.send_response(200 if payload is not None else 503)
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Player) as player:
            endpoints = server.occupancy_config(
                {
                    "GATEWAY_SLOT_STATUS_ORIGIN": f"http://127.0.0.1:{player.server_port}"
                },
                self.config,
            )
            monitor = server.OccupancyMonitor(self.registry, endpoints)
            handler = partial(server.LandingHandler, directory=str(ROOT / "landing"))
            with (
                mock.patch.object(
                    server.LandingHandler, "slot_registry", self.registry
                ),
                mock.patch.object(server.LandingHandler, "occupancy_monitor", monitor),
                mock.patch.object(server.LandingHandler, "log_message"),
                ThreadingHTTPServer(("127.0.0.1", 0), handler) as landing,
            ):
                threads = [
                    threading.Thread(target=httpd.serve_forever)
                    for httpd in (player, landing)
                ]
                for thread in threads:
                    thread.start()
                try:
                    for expected in ([True, False, None], [False, True, True]):
                        for account in endpoints:
                            monitor.observe(account)
                        for path in (
                            "slots.json?account=evil&in_use=false",
                            "slots.js",
                        ):
                            with urlopen(
                                f"http://127.0.0.1:{landing.server_port}/{path}",
                                timeout=5,
                            ) as response:
                                data = response.read().decode()
                                self.assertEqual(
                                    response.headers["Cache-Control"], "no-store"
                                )
                            self.assertNotIn("must-not-leak", data)
                            self.assertNotIn(str(player.server_port), data)
                            if path.startswith("slots.json"):
                                slots = json.loads(data)
                            else:
                                slots = json.loads(
                                    data.split("window.GATEWAY_SLOTS = ")[1][:-2]
                                )
                            self.assertEqual(
                                [slot["in_use"] for slot in slots], expected
                            )
                        payloads["/LGplayer01/api/sessions"] = {"sessions": []}
                        payloads["/LGplayer02/api/sessions"] = {"sessions": [{}]}
                        payloads["/LGplayer03/api/sessions"] = {"sessions": [{}]}
                finally:
                    for httpd in (player, landing):
                        httpd.shutdown()
                    for thread in threads:
                        thread.join(timeout=5)

    def test_browser_refreshes_all_slots_and_clears_stale_status(self):
        script = """
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
class Element {
  constructor() { this.children = []; this.style = {setProperty() {}}; }
  append(...items) { this.children.push(...items); }
  setAttribute() {}
}
const list = new Element();
const error = new Element();
const slots = [1, 2, 3].map(n => ({account: `player${n}`, url: `/${n}/?q=1#original`, in_use: null}));
const callbacks = [];
let result = slots.map((slot, i) => ({...slot, in_use: i === 0}));
let failed = false;
let ok = true;
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), {
  URL,
  window: {GATEWAY_SLOTS: slots},
  document: {baseURI: "https://gateway/", getElementById: id => id === "slots" ? list : error,
    createElement: () => new Element()},
  AbortSignal: {timeout: ms => {assert.equal(ms, 4000); return {};}},
  fetch: async (url, options) => {
    assert.equal(url, "slots.json");
    assert.equal(options.cache, "no-store");
    if (failed) throw Error("offline");
    return {ok, json: async () => result};
  },
  setTimeout: (callback, delay) => {assert.equal(delay, 5000); callbacks.push(callback);},
});
const labels = () => list.children.map(card => card.children[0].children[1].textContent);
const actions = () => list.children.map(card => card.children[1].children[1].textContent);
const hrefs = () => list.children.map(card => card.href);
const states = () => list.children.map(card => card.className);
setImmediate(async () => {
  assert.deepEqual(labels(), ["Slot is [IN USE]", "Slot is [OPEN]", "Slot is [OPEN]"]);
  assert.deepEqual(states(), ["slot occupied", "slot playable", "slot playable"]);
  assert.deepEqual(actions(), ["Watch", "Play", "Play"]);
  assert.deepEqual(hrefs(), ["https://gateway/1/?q=1#shared", "https://gateway/2/?q=1#original", "https://gateway/3/?q=1#original"]);
  result = slots.map((slot, i) => ({...slot, in_use: i !== 0}));
  await callbacks.shift()();
  assert.deepEqual(labels(), ["Slot is [OPEN]", "Slot is [IN USE]", "Slot is [IN USE]"]);
  assert.deepEqual(states(), ["slot playable", "slot occupied", "slot occupied"]);
  assert.deepEqual(hrefs(), ["https://gateway/1/?q=1#original", "https://gateway/2/?q=1#shared", "https://gateway/3/?q=1#shared"]);
  for (const bad of [[], {}, [{account: "player1", in_use: "false"}]]) {
    result = bad;
    await callbacks.shift()();
    assert.ok(labels().every(label => label === "Slot is [UNKNOWN]"));
    assert.ok(states().every(state => state === "slot unknown"));
    assert.deepEqual(hrefs(), slots.map(slot => `https://gateway${slot.url}`));
  }
  failed = true;
  await callbacks.shift()();
  assert.ok(labels().every(label => label === "Slot is [UNKNOWN]"));
  failed = false;
  ok = false;
  await callbacks.shift()();
  assert.ok(labels().every(label => label === "Slot is [UNKNOWN]"));
  ok = true;
  result = slots.map(slot => ({...slot, in_use: true}));
  await callbacks.shift()();
  assert.ok(labels().every(label => label === "Slot is [IN USE]"));
  assert.ok(states().every(state => state === "slot occupied"));
  assert.deepEqual(hrefs(), slots.map(slot => `https://gateway${slot.url.replace("#original", "#shared")}`));
  assert.equal(list.children.length, 3);
});
"""
        subprocess.run(
            ["node", "-e", script, str(ROOT / "landing/page.js")],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
