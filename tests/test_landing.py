from functools import partial
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest import mock
from urllib.request import urlopen
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
LANDING = ROOT / "landing"
sys.path.insert(0, str(LANDING))

import server  # noqa: E402


class LandingPageTest(unittest.TestCase):
    def test_access_disclaimer_is_not_displayed(self):
        html = (LANDING / "index.html").read_text()
        self.assertNotIn(
            "Viewer counts do not indicate slot ownership. The authenticated "
            "gateway enforces access when enabled; otherwise, protect player "
            "routes with your own access controls.",
            html,
        )
        self.assertNotIn("access is not enforced by this page", html)

    def test_static_page_and_slots_include_unavailable_status_without_configuration(
        self,
    ):
        registry = server.SlotRegistry(
            server.SessionConfig.from_env(
                {
                    "GATEWAY_SLOT_COUNT": "2",
                    "GATEWAY_SLOT_PATH": "/{account}/",
                }
            )
        )
        slots = server.render_slots(
            [{**slot, "in_use": None} for slot in registry.snapshot()]
        )
        handler = partial(server.LandingHandler, directory=str(LANDING))
        with (
            mock.patch.object(server.LandingHandler, "slot_registry", registry),
            mock.patch.object(server.LandingHandler, "log_message"),
            server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as httpd,
        ):
            thread = threading.Thread(target=httpd.serve_forever)
            thread.start()
            base = f"http://127.0.0.1:{httpd.server_port}"
            try:
                with urlopen(f"{base}/status.json", timeout=5) as response:
                    self.assertEqual(json.loads(response.read()), {"online": None})
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                with urlopen(f"{base}/status.js", timeout=5) as response:
                    self.assertIn(b"status.json", response.read())
                with urlopen(f"{base}/slots.js", timeout=5) as response:
                    self.assertEqual(response.read(), slots)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                with urlopen(f"{base}/", timeout=5) as response:
                    page = response.read().decode()
                    self.assertEqual(
                        response.headers["Content-Type"].split(";")[0], "text/html"
                    )
                self.assertNotIn("{{PUBLIC_URL}}", page)
                self.assertNotIn('property="og:image"', page)
                self.assertIn("og:title", page)
                for path in (
                    "page.js",
                    "status.js",
                    "wizard.js",
                    "narsie.js",
                    "style.css",
                    "assets/layer1.webp",
                    "assets/preview.png",
                    "assets/banners/alert.svg",
                    "assets/favicon.svg",
                    "assets/favicon.ico",
                    "assets/favicon-32.png",
                    "assets/apple-touch-icon.png",
                    "assets/sprites/clown.webp",
                ):
                    with self.subTest(path=path):
                        with urlopen(f"{base}/{path}", timeout=5) as response:
                            self.assertEqual(
                                response.read(), (LANDING / path).read_bytes()
                            )
            finally:
                httpd.shutdown()
                thread.join(timeout=5)
        html = (LANDING / "index.html").read_text()
        for tag in (
            '<link rel="icon" href="assets/favicon.svg" type="image/svg+xml">',
            '<link rel="icon" href="assets/favicon-32.png" type="image/png" sizes="32x32">',
            '<link rel="icon" href="assets/favicon.ico" sizes="any">',
            '<link rel="apple-touch-icon" href="assets/apple-touch-icon.png">',
        ):
            self.assertIn(tag, html)
        self.assertIn('src="status.js"', html)
        self.assertIn('class="server-status"', html)

    def test_wiki_sprites_are_attributed_and_displayed(self):
        html = (LANDING / "index.html").read_text()
        css = (LANDING / "style.css").read_text()
        attribution = (LANDING / "assets/ATTRIBUTION.md").read_text()
        self.assertIn('href="assets/ATTRIBUTION.md"', html)
        self.assertNotIn("PotatoMasher", html)
        self.assertNotIn("WJohnston", html)
        self.assertNotIn("scriptis", html)
        self.assertNotIn("CC BY-SA 3.0", html)
        self.assertNotIn("CC BY-NC-SA 4.0", html)
        self.assertNotIn("GNU AGPL v3.0", html)
        sources = {
            "narsie": (
                "narsie.gif",
                "c84eccc9-775b-4f0a-996d-f62a18193f43",
            ),
            "alien": ("alien.png", "c3955ad9-14d8-4d13-a967-ab7e95af6f03"),
            "operative": (
                "operative.png",
                "89ee354c-4b68-4661-944b-0c88a11a8411",
            ),
            "wizard": ("wizard.png", "fd8813b9-0dac-47b9-ab8f-40c0070f6bbc"),
            "singularity": (
                "singularity.gif",
                "3858a45e-ce06-463f-a429-f5ad967531d0",
            ),
        }
        for name, (filename, asset_id) in sources.items():
            with self.subTest(sprite=name):
                self.assertRegex(html, rf'class="[^"]*\b{name}\b')
                self.assertIn(f'src="assets/sprites/{filename}"', html)
                self.assertTrue((LANDING / "assets/sprites" / filename).is_file())
                self.assertIn(asset_id, attribution)
        self.assertNotRegex(html, r'src="https://github\.com/user-attachments/')
        self.assertIn("PotatoMasher", attribution)
        self.assertIn("WJohnston", attribution)
        self.assertIn("https://wiki.tgstation13.org/User:Kingfish", attribution)
        self.assertIn("CC BY-NC-SA 4.0", attribution)
        self.assertIn("Repository copies:", attribution)
        self.assertIn("Narsie GIF retains its animation", attribution)
        self.assertIn(".character {", css)
        self.assertIn("animation: drift 96s linear infinite", css)
        self.assertIn(".alien { animation-delay: -24s; }", css)
        self.assertIn(".operative { animation-delay: -48s; }", css)
        self.assertIn("animation: wizard-drift 96s linear -72s infinite", css)
        self.assertIn("animation: wizard-spin 96s linear -72s infinite", css)
        self.assertIn(".narsie-anchor { position: fixed; bottom: 0; left: 50%", css)
        self.assertIn(".singularity { position: absolute; top: 50%; left: 50%", css)
        self.assertIn('background-image: url("assets/layer1.webp")', css)
        self.assertIn("background-repeat: repeat", css)
        self.assertIn("@keyframes background-drift", css)
        self.assertIn("animation: background-drift 180s linear infinite", css)
        self.assertIn("scriptis", attribution)
        self.assertIn("GNU AGPL v3.0", attribution)

    def test_station_alert_banner_is_used_and_has_gator_features(self):
        html = (LANDING / "index.html").read_text()
        banner = (LANDING / "assets/banners/alert.svg").read_text()
        self.assertIn(
            '<img class="landing-banner" src="assets/banners/alert.svg" alt="LazorGator Party 13">',
            html,
        )
        self.assertIn(
            ".landing-banner { position: relative; z-index: 2;",
            (LANDING / "style.css").read_text(),
        )
        self.assertIn("red eye lasers", banner)
        self.assertIn('filter id="laser-glow"', banner)
        self.assertIn('stroke="#f8f2d5"', banner)
        self.assertIn('fill="#ff263e"', banner)

    def test_favicon_has_banner_teeth_and_foreground_lasers(self):
        banner = ET.parse(LANDING / "assets/banners/alert.svg").getroot()
        favicon = ET.parse(LANDING / "assets/favicon.svg").getroot()
        banner_teeth = [
            element.attrib for element in banner if element.get("stroke") == "#f8f2d5"
        ]
        favicon_teeth = [
            element.attrib for element in favicon if element.get("stroke") == "#f8f2d5"
        ]
        self.assertEqual(len(banner_teeth), 2)
        self.assertEqual(favicon_teeth, banner_teeth)
        self.assertEqual(favicon[-1].tag, "{http://www.w3.org/2000/svg}path")
        self.assertEqual(favicon[-1].get("stroke"), "#ff3445")
        self.assertEqual(favicon[-1].get("d"), "M163 130 237 118M180 130 237 142")

    def test_banner_starts_one_tenth_of_the_viewport_below_the_top(self):
        css = (LANDING / "style.css").read_text()
        self.assertRegex(
            css,
            r"main \{[^}]*margin: 0 auto auto; padding: 10vh 24px 32px;",
        )
        self.assertRegex(
            css, r"@media \(max-width: 480px\) \{\s*main \{ padding: 10vh 16px 24px;"
        )

    def test_one_decorative_clown_moves_and_respects_reduced_motion(self):
        html = (LANDING / "index.html").read_text()
        css = (LANDING / "style.css").read_text()
        self.assertEqual(html.count('src="assets/sprites/clown.webp"'), 1)
        self.assertIn('class="space" aria-hidden="true"', html)
        self.assertIn("@keyframes drift", css)
        self.assertIn("animation: drift 96s linear infinite", css)
        self.assertIn("translate(calc(100vw - 80px), 20vh)", css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)
        self.assertIn(".character { animation: none;", css)

    def test_server_status_dot_pulses_by_availability_and_respects_reduced_motion(self):
        css = (LANDING / "style.css").read_text()
        html = (LANDING / "index.html").read_text()
        self.assertIn(
            '#server-online[data-state="online"]::before { background: #54ed91;',
            css,
        )
        self.assertIn(
            '#server-online[data-state="unavailable"]::before { background: #ff5261;',
            css,
        )
        self.assertIn("@keyframes status-pulse", css)
        self.assertIn('id="server-online" data-state="unavailable" role="status"', html)
        self.assertIn("#server-online::before { animation: none; }", css)

    def test_floating_sprites_share_a_height_and_preserve_aspect_ratio(self):
        css = (LANDING / "style.css").read_text()
        self.assertRegex(
            css,
            r"\.character-button img \{[^}]*height: clamp\([^;]+\); width: auto;",
        )

    def test_floating_sprites_have_a_halo_but_narsie_does_not(self):
        css = (LANDING / "style.css").read_text()
        self.assertRegex(
            css,
            r"\.character-button img \{[^}]*"
            r"filter: drop-shadow\(0 0 3px rgba\(255, 255, 255, \.65\)\);",
        )
        self.assertNotRegex(css, r"\.narsie img \{[^}]*filter:")

    def test_slots_use_a_compact_scrollable_grid_with_centered_last_row(self):
        css = (LANDING / "style.css").read_text()
        self.assertRegex(
            css,
            r"\.slots \{[^}]*display: flex; flex-wrap: wrap; "
            r"justify-content: center;[^}]*max-height: 50vh; overflow-y: auto;",
        )
        self.assertRegex(
            css, r"\.slot \{\s*flex: 0 0 calc\(\(100% - \(var\(--columns, 1\) - 1\)"
        )
        self.assertRegex(css, r"\.slot-details \{[^}]*overflow-wrap: anywhere;")
        self.assertNotIn("min-height: 132px", css)

    def test_sprites_are_above_page_content_during_normal_and_vortex_states(self):
        css = (LANDING / "style.css").read_text()
        self.assertRegex(css, r"\.character-layer \{[^}]*z-index: 6;")
        self.assertRegex(css, r"\.narsie-anchor \{[^}]*z-index: 5;")
        self.assertNotRegex(css, r"\.character-layer\.in-vortex \{[^}]*z-index:")
        self.assertRegex(css, r"footer \{[^}]*z-index: 4;")

    def test_clown_alien_operative_and_wizard_sprites_share_dimensions(self):
        sprites = LANDING / "assets/sprites"
        dimensions = {}
        for name in ("clown.webp", "alien.png", "operative.png", "wizard.png"):
            data = (sprites / name).read_bytes()
            if name.endswith(".png"):
                self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(data[12:16], b"IHDR")
                dimensions[name] = (
                    int.from_bytes(data[16:20], "big"),
                    int.from_bytes(data[20:24], "big"),
                )
            else:
                self.assertEqual(data[12:16], b"VP8L")
                self.assertEqual(data[20], 0x2F)
                b0, b1, b2, b3 = data[21:25]
                dimensions[name] = (
                    1 + b0 + ((b1 & 0x3F) << 8),
                    1 + (b1 >> 6) + (b2 << 2) + ((b3 & 0x0F) << 10),
                )
        self.assertEqual(set(dimensions.values()), {(32, 32)})

    def test_public_url_must_be_an_http_origin(self):
        self.assertEqual(server.public_url({}), "")
        self.assertEqual(
            server.public_url({"GATEWAY_PUBLIC_URL": " https://play.example.test/ "}),
            "https://play.example.test",
        )
        self.assertEqual(
            server.public_url({"GATEWAY_PUBLIC_URL": "http://localhost:8080"}),
            "http://localhost:8080",
        )
        for value in (
            "play.example.test",
            "ftp://play.example.test",
            "https://play.example.test/path",
            "https://play.example.test?x=1",
            "https://user@play.example.test",
            "https://play.example.test:99999",
            'https://a"><script>',
        ):
            with self.subTest(value=value), self.assertRaises(server.ConfigError):
                server.public_url({"GATEWAY_PUBLIC_URL": value})

    def test_index_renders_absolute_preview_urls_only_with_a_base_url(self):
        html = (LANDING / "index.html").read_text()
        rendered = server.render_index(html, "https://play.example.test")
        self.assertNotIn("{{PUBLIC_URL}}", rendered)
        for tag in (
            '<meta property="og:url" content="https://play.example.test/">',
            '<meta property="og:image" content="https://play.example.test/assets/preview.png">',
            '<meta name="twitter:image" content="https://play.example.test/assets/preview.png">',
            '<link rel="canonical" href="https://play.example.test/">',
            '<meta name="twitter:card" content="summary_large_image">',
            '<meta property="og:image:width" content="1200">',
            '<meta property="og:image:height" content="630">',
        ):
            self.assertIn(tag, rendered)
        for prefix in ("og:title", "og:description", "og:type", "og:image:alt"):
            self.assertIn(f'property="{prefix}"', rendered)
        self.assertIn('name="twitter:image:alt"', rendered)
        bare = server.render_index(html, "")
        self.assertNotIn("{{PUBLIC_URL}}", bare)
        self.assertNotIn('property="og:image"', bare)
        self.assertNotIn("canonical", bare)
        self.assertIn('property="og:title"', bare)
        self.assertIn("<title>LazorGator Party</title>", bare)

    def test_preview_image_is_a_1200x630_png_and_attributed(self):
        data = (LANDING / "assets/preview.png").read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(
            (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")),
            (1200, 630),
        )
        self.assertLess(len(data), 5 * 1024 * 1024)
        attribution = (LANDING / "assets/ATTRIBUTION.md").read_text()
        self.assertIn("preview.png", attribution)

    def test_smoke_test_fetches_the_tiled_background_asset(self):
        smoke = (ROOT / "tests/smoke-landing.sh").read_text()
        self.assertIn('curl -fsS "$base/assets/layer1.webp"', smoke)
        self.assertIn(
            "for asset in clown.webp alien.png operative.png wizard.png narsie.gif singularity.gif;",
            smoke,
        )
        self.assertIn("Web/P image", smoke)

    def test_query_configuration_is_separate_from_play_host(self):
        self.assertIsNone(server.query_config({}))
        self.assertEqual(
            server.query_config(
                {
                    "GATEWAY_QUERY_HOST": "game.example.test",
                    "GATEWAY_QUERY_PORT": "1337",
                    "GATEWAY_PLAY_HOST": "play.example.test",
                }
            ),
            ("game.example.test", 1337),
        )
        for env in (
            {"GATEWAY_QUERY_HOST": "game.example"},
            {"GATEWAY_QUERY_PORT": "1337"},
            {"GATEWAY_QUERY_HOST": "game.example:1337", "GATEWAY_QUERY_PORT": "1"},
            {"GATEWAY_QUERY_HOST": "game.example", "GATEWAY_QUERY_PORT": "0"},
            {"GATEWAY_QUERY_HOST": "game.example", "GATEWAY_QUERY_PORT": "65536"},
            {"GATEWAY_QUERY_HOST": "game.example", "GATEWAY_QUERY_PORT": "-1"},
        ):
            with self.subTest(env=env), self.assertRaises(server.ConfigError):
                server.query_config(env)

    def test_game_status_maps_only_public_fields(self):
        response = {
            "map_name": "MetaStation",
            "players": 12,
            "round_duration": 3661,
            "gamestate": 3,
            "popcap": 100,
            "host": "private",
        }
        with mock.patch.object(
            server.subprocess,
            "run",
            return_value=mock.Mock(stdout=json.dumps(response).encode()),
        ) as run:
            self.assertEqual(
                server.fetch_status("game.example", 1337),
                {
                    "online": True,
                    "map": "MetaStation",
                    "round_seconds": 3661,
                    "players": 12,
                    "popcap": 100,
                },
            )
        run.assert_called_once_with(
            ["byond-wire", "game.example", "1337", "?status&format=json"],
            capture_output=True,
            check=True,
            timeout=7,
        )

    def test_game_status_rejects_invalid_values_and_maps_lobby(self):
        response = {
            "map_name": "Loading...",
            "players": 0,
            "round_duration": 0,
            "gamestate": 1,
        }
        with mock.patch.object(server.subprocess, "run") as run:
            run.return_value.stdout = json.dumps(response).encode()
            status = server.fetch_status("game.example", 1337)
            self.assertIsNone(status["round_seconds"])
            self.assertIsNone(status["popcap"])
            for value in (
                {**response, "players": -1},
                {**response, "players": True},
                {**response, "gamestate": True},
                {**response, "round_duration": -1},
                {**response, "popcap": True},
            ):
                with self.subTest(value=value):
                    run.return_value.stdout = json.dumps(value).encode()
                    with self.assertRaises(ValueError):
                        server.fetch_status("game.example", 1337)
            for invalid in (b"3", b"{broken", b"[]"):
                with self.subTest(invalid=invalid):
                    run.return_value.stdout = invalid
                    with self.assertRaises((ValueError, json.JSONDecodeError)):
                        server.fetch_status("game.example", 1337)

    def test_status_monitor_never_serves_stale_data(self):
        monitor = server.StatusMonitor(("example", 1337))
        monitor.value = {"online": True}
        with mock.patch.object(server.time, "monotonic", return_value=100):
            monitor.updated = 99
            self.assertEqual(monitor.snapshot(), {"online": True})
            monitor.updated = 1
            self.assertEqual(monitor.snapshot(), {"online": None})

    def test_status_monitor_clears_value_on_query_failure(self):
        monitor = server.StatusMonitor(("example", 1337))
        monitor.value = {"online": True}
        for error in (
            subprocess.TimeoutExpired("byond-wire", 7),
            subprocess.CalledProcessError(1, "byond-wire"),
            ValueError("invalid response"),
        ):
            with (
                self.subTest(error=error),
                mock.patch.object(server, "fetch_status", side_effect=error),
                mock.patch.object(server.time, "sleep", side_effect=StopIteration),
                self.assertRaises(StopIteration),
            ):
                monitor.run()
            self.assertEqual(monitor.snapshot(), {"online": None})

    def test_status_panel_refresh_and_failure(self):
        script = """
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const elements = Object.fromEntries(["server-online", "server-map", "server-round", "server-players"].map(id => [id, {}]));
elements["server-online"].dataset = {state: "unavailable"};
elements["server-online"].textContent = "UNAVAILABLE";
let availabilityUpdates = 0;
Object.defineProperty(elements["server-online"], "textContent", {
  get() { return this.value; },
  set(value) { availabilityUpdates++; this.value = value; },
});
elements["server-online"].value = "UNAVAILABLE";
const callbacks = [];
let result = {online: true, map: "<script>", players: 12, popcap: 0, round_seconds: 90061};
let failed = false;
const context = {
  document: {getElementById: id => elements[id]},
  window: {},
  AbortSignal: { timeout: ms => { assert.strictEqual(ms, 4000); return {}; } },
  fetch: async () => {
    if (failed) throw new Error("timeout");
    return {ok: true, json: async () => result};
  },
  setTimeout: (callback, delay) => {assert.strictEqual(delay, 5000); callbacks.push(callback);},
};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);
setImmediate(async () => {
  assert.strictEqual(elements["server-online"].textContent, "ONLINE");
  assert.strictEqual(elements["server-online"].dataset.state, "online");
  assert.strictEqual(availabilityUpdates, 1);
  assert.strictEqual(elements["server-map"].textContent, "<script>");
  assert.strictEqual(elements["server-round"].textContent, "25:01:01");
  assert.strictEqual(elements["server-players"].textContent, "12 / ∞");
  await callbacks.shift()();
  assert.strictEqual(availabilityUpdates, 1);
  failed = true;
  await callbacks.shift()();
  assert.strictEqual(elements["server-online"].textContent, "UNAVAILABLE");
  assert.strictEqual(elements["server-online"].dataset.state, "unavailable");
  assert.strictEqual(availabilityUpdates, 2);
  assert.strictEqual(elements["server-map"].textContent, "--");
  failed = false;
  result = {online: true, map: "Station", players: 1, popcap: null, round_seconds: null};
  await callbacks.shift()();
  assert.strictEqual(elements["server-online"].textContent, "ONLINE");
  assert.strictEqual(elements["server-online"].dataset.state, "online");
  assert.strictEqual(availabilityUpdates, 3);
  assert.strictEqual(elements["server-round"].textContent, "--:--:--");
  assert.strictEqual(elements["server-players"].textContent, "1 / ?");
});
"""
        subprocess.run(
            ["node", "-e", script, str(LANDING / "status.js")],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        html = (LANDING / "index.html").read_text()
        self.assertIn(
            'id="server-online" data-state="unavailable" role="status" '
            'aria-live="polite" aria-atomic="true"',
            html,
        )
        self.assertLess(
            html.index("</span>", html.index('id="server-online"')),
            html.index('id="server-round"'),
        )

    def test_image_serves_only_page_files_and_attribution(self):
        dockerfile = (LANDING / "Dockerfile").read_text()
        self.assertRegex(
            dockerfile, r"(?m)^FROM python:3\.12-alpine@sha256:[0-9a-f]{64}$"
        )
        copies = [
            line.split()[1:]
            for line in dockerfile.splitlines()
            if line.startswith("COPY ")
        ]
        self.assertEqual(
            copies,
            [
                ["landing/requirements.txt", "/opt/landing/requirements.txt"],
                [
                    "landing/index.html",
                    "landing/page.js",
                    "landing/status.js",
                    "landing/wizard.js",
                    "landing/narsie.js",
                    "landing/style.css",
                    "/srv/landing/",
                ],
                ["landing/assets/sprites/", "/srv/landing/assets/sprites/"],
                [
                    "landing/assets/ATTRIBUTION.md",
                    "landing/assets/layer1.webp",
                    "/srv/landing/assets/",
                ],
                [
                    "landing/assets/favicon.svg",
                    "landing/assets/favicon.ico",
                    "landing/assets/favicon-32.png",
                    "landing/assets/apple-touch-icon.png",
                    "/srv/landing/assets/",
                ],
                [
                    "landing/assets/banners/alert.svg",
                    "/srv/landing/assets/banners/alert.svg",
                ],
                ["landing/assets/preview.png", "/srv/landing/assets/preview.png"],
                ["landing/server.py", "landing/sessions.py", "/opt/landing/"],
            ],
        )
        served = {path.name for path in LANDING.iterdir() if path.suffix != ".pyc"} - {
            "Dockerfile",
            "README.md",
            "server.py",
            "sessions.py",
            "manager.py",
            "requirements.txt",
            "__pycache__",
            "assets",
        }
        self.assertEqual(served, {Path(path).name for path in copies[1][:-1]})
        self.assertEqual(
            {path.name for path in (LANDING / "assets/sprites").iterdir()},
            {
                "clown.webp",
                "alien.png",
                "operative.png",
                "wizard.png",
                "narsie.gif",
                "singularity.gif",
            },
        )
        self.assertIn("USER 65534:65534", dockerfile)
        self.assertIn('CMD ["python3", "/opt/landing/server.py"]', dockerfile)
        self.assertEqual(server.PAGE_ROOT, "/srv/landing")
        self.assertIn("HEALTHCHECK", dockerfile)

    def test_smoke_test_configures_slots_and_checks_attribution(self):
        smoke = (ROOT / "tests/smoke-landing.sh").read_text()
        self.assertIn("-e GATEWAY_PLAY_HOST=play.example.test", smoke)
        self.assertIn("https://play.example.test/LGplayer02/", smoke)
        self.assertIn("GATEWAY_PLAY_HOST='bad host'", smoke)
        self.assertNotIn("-v ", smoke)
        self.assertIn("--read-only --cap-drop ALL", smoke)
        self.assertIn("-p 127.0.0.1::8000", smoke)
        for path in (
            "slots.js",
            "page.js",
            "wizard.js",
            "narsie.js",
            "clown.webp",
            "alien.png",
            "operative.png",
            "wizard.png",
            "narsie.gif",
            "singularity.gif",
            "$base/assets/sprites/$asset",
            "assets/layer1.webp",
            "assets/preview.png",
            "GATEWAY_PUBLIC_URL=https://play.example.test",
            "og:image",
            "assets/ATTRIBUTION.md",
            "assets/favicon.svg",
            "assets/favicon.ico",
            "assets/favicon-32.png",
            "assets/apple-touch-icon.png",
        ):
            with self.subTest(path=path):
                self.assertIn(path, smoke)
        self.assertNotRegex(smoke.lower(), r"password|secret|token")

    def test_character_bubbles_restart_and_expire(self):
        script = """
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
let nextTimer = 0;
const timers = new Map();
const speakers = ["*honk*", "*hiss*", "Guys? Where are you?", "I CAST REGULAR MISSILE"]
  .map(message => {
    const bubble = { hidden: true, textContent: "" };
    const button = {
      dataset: { message },
      nextElementSibling: bubble,
      addEventListener: (type, callback) => {
        assert.strictEqual(type, "click");
        button.click = callback;
      },
    };
    return { button, bubble, message };
  });
const context = {
  document: { querySelectorAll: selector => {
    assert.strictEqual(selector, ".character-button");
    return speakers.map(speaker => speaker.button);
  }},
  setTimeout: (callback, delay) => {
    assert.strictEqual(delay, 4000);
    timers.set(++nextTimer, callback);
    return nextTimer;
  },
  clearTimeout: id => timers.delete(id),
};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);
for (const { button, bubble, message } of speakers) {
  assert.strictEqual(bubble.hidden, true);
  button.click();
  assert.strictEqual(bubble.hidden, false);
  assert.strictEqual(bubble.textContent, message);
  assert.strictEqual(timers.size, 1);
  const firstTimer = nextTimer;
  button.click();
  assert.strictEqual(timers.size, 1);
  assert.strictEqual(timers.has(firstTimer), false);
  const activeTimer = nextTimer;
  timers.get(activeTimer)();
  timers.delete(activeTimer);
  assert.strictEqual(bubble.hidden, true);
  assert.strictEqual(bubble.textContent, "");
}
"""
        subprocess.run(
            ["node", "-e", script, str(LANDING / "wizard.js")],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        html = (LANDING / "index.html").read_text()
        self.assertIn('type="button" aria-label="Activate wizard"', html)
        self.assertIn('aria-label="Clown" data-message="*honk*"', html)
        self.assertIn('aria-label="Alien" data-message="*hiss*"', html)
        self.assertIn('aria-label="Operator" data-message="Guys? Where are you?"', html)
        self.assertEqual(html.count('class="speech-bubble"'), 4)
        self.assertIn(
            'id="wizard-bubble" class="speech-bubble" role="status" hidden', html
        )

    def test_narsie_summons_a_singularity_then_restores_the_orbits(self):
        html = (LANDING / "index.html").read_text()
        self.assertIn('<script defer src="narsie.js"></script>', html)
        self.assertIn('<button class="narsie" type="button" aria-label=', html)
        self.assertIn('class="singularity" aria-hidden="true" hidden', html)
        script = """
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const style = () => ({removeProperty(key) { delete this[key]; }});
const attributes = new Map();
const button = {
  getBoundingClientRect: () => ({left: 300, top: 400, width: 200, height: 200}),
  getAttribute: name => attributes.get(name),
  setAttribute: (name, value) => attributes.set(name, value),
  removeAttribute: name => attributes.delete(name),
  addEventListener: (event, callback) => { button[event] = callback; },
};
const singularity = {hidden: true, style: style()};
const image = {style: style()};
const sprite = {
  style: style(),
  getBoundingClientRect: () => ({left: 130, top: 130, width: 40, height: 40}),
  querySelector: () => image,
};
const layer = {
  clientWidth: 800, clientHeight: 600, querySelectorAll: () => [sprite],
  classList: new Set(),
};
layer.classList.remove = name => layer.classList.delete(name);
const motion = {matches: false};
const callbacks = [];
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), {
  document: {querySelector: name => ({
    ".narsie": button, ".singularity": singularity, ".character-layer": layer,
  })[name]},
  matchMedia: () => motion,
  requestAnimationFrame: callback => callbacks.push(callback),
});
const tick = now => callbacks.shift()(now);
const center = () => sprite.style.translate.split(" ").map(value => 150 + parseFloat(value));

button.click();
button.click();
assert.equal(callbacks.length, 1);
assert.ok(layer.classList.has("in-vortex"));
tick(0);
assert.equal(singularity.hidden, false);
assert.equal(singularity.style.opacity, 0);
assert.ok(Math.hypot(center()[0] - 150, center()[1] - 150) < 0.001);
tick(600);
assert.equal(singularity.style.opacity, 1);
tick(2900);
assert.ok(Math.hypot(center()[0] - 400, center()[1] - 500) < 25);
assert.ok(parseFloat(image.style.rotate) > 10);
tick(3000);
const ejectionY = center()[1];
tick(3050);
assert.ok(ejectionY - center()[1] > 25);
tick(3400);
assert.ok(singularity.style.opacity > 0 && singularity.style.opacity < 1);
let prevX = center()[0];
let bounced = false;
for (let time = 3450; time <= 8000; time += 50) {
  tick(time);
  const [x, y] = center();
  assert.ok(x >= 20 && x <= 780 && y >= 20 && y <= 580);
  bounced ||= x > prevX;
  prevX = x;
}
assert.ok(bounced);
assert.equal(singularity.hidden, true);
assert.equal(singularity.style.opacity, 0);
assert.ok(layer.classList.has("in-vortex"));
tick(9990);
assert.ok(Math.hypot(center()[0] - 150, center()[1] - 150) < 1);
tick(10000);
assert.equal(callbacks.length, 0);
assert.equal(singularity.hidden, true);
assert.equal(attributes.has("aria-disabled"), false);
assert.equal(layer.classList.size, 0);
assert.equal(sprite.style.translate, undefined);
assert.equal(image.style.rotate, undefined);

motion.matches = true;
button.click();
tick(11000);
assert.equal(singularity.hidden, false);
assert.equal(singularity.style.opacity, 1);
assert.equal(layer.classList.size, 0);
assert.equal(sprite.style.translate, undefined);
tick(14000);
assert.equal(singularity.hidden, true);
"""
        subprocess.run(
            ["node", "-e", script, str(LANDING / "narsie.js")],
            check=True,
            timeout=30,
        )

    def render(self, slots=None, js=None, ownership=None):
        script = """
const fs = require("fs");
const vm = require("vm");
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.hidden = true; this.style = { setProperty: (name, value) => { this[name] = value; } }; }
  append(...children) { this.children.push(...children); }
  setAttribute(name, value) { this[name] = value; }
  addEventListener(name, callback) { this[name + "Handler"] = callback; }
}
const list = new Element("div");
const error = new Element("p");
const context = {
  URL, Date,
  sessionStorage: {getItem: () => "t".repeat(43), removeItem() {}},
  window: {GATEWAY_AUTH_ENABLED: process.env.GATEWAY_TEST_AUTH === "true",
           location: {assign: value => {context.location = value;}}},
  fetch: async url => ({
    ok: true, status: 200,
    json: async () => url === "/_gateway/ownership"
      ? JSON.parse(process.env.GATEWAY_TEST_OWNERSHIP || "{}")
      : url === "/_gateway/occupancy"
      ? Object.fromEntries(context.window.GATEWAY_SLOTS.map(slot => [slot.account, slot.in_use ?? null]))
      : context.window.GATEWAY_SLOTS,
  }),
  AbortSignal: {timeout: () => ({})},
  setTimeout: () => {},
  setInterval: () => {},
  document: {
    baseURI: "https://gateway.example/landing/",
    getElementById: id => id === "slots" ? list : error,
    createElement: tag => new Element(tag),
  },
};
vm.createContext(context);
if (process.argv[2] === "js") {
  vm.runInContext(process.argv[3], context);
} else {
  context.window.GATEWAY_SLOTS = JSON.parse(process.argv[3]);
}
vm.runInContext(fs.readFileSync(process.argv[1] + "/page.js", "utf8"), context);
setImmediate(() => process.stdout.write(JSON.stringify({list, error})));
"""
        env = os.environ.copy()
        env["GATEWAY_TEST_AUTH"] = "true" if ownership is not None else "false"
        env["GATEWAY_TEST_OWNERSHIP"] = json.dumps(ownership or {})
        result = subprocess.run(
            [
                "node",
                "-e",
                script,
                str(LANDING),
                "js" if js is not None else "-",
                js if js is not None else json.dumps(slots),
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
            env=env,
        )
        return json.loads(result.stdout)

    def test_default_slot(self):
        js = server.render_slots(server.build_slots({})).decode()
        result = self.render(js=js)
        card = result["list"]["children"][0]
        self.assertEqual(card["href"], "http://localhost:8080/")
        self.assertEqual(
            card["children"][0]["children"][0]["textContent"], "LGplayer01"
        )
        self.assertTrue(result["error"]["hidden"])

    def test_play_host_generates_slot_links(self):
        slots = server.build_slots(
            {
                "GATEWAY_PLAY_HOST": "play.lazorgator.party",
                "GATEWAY_SLOT_COUNT": "2",
                "GATEWAY_SLOT_PATH": "/{account}/",
            }
        )
        self.assertEqual(
            slots,
            [
                {
                    "account": "LGplayer01",
                    "url": "https://play.lazorgator.party/LGplayer01/",
                    "state": None,
                },
                {
                    "account": "LGplayer02",
                    "url": "https://play.lazorgator.party/LGplayer02/",
                    "state": None,
                },
            ],
        )
        result = self.render(js=server.render_slots(slots).decode())
        hrefs = [card["href"] for card in result["list"]["children"]]
        self.assertEqual(
            hrefs,
            [
                "https://play.lazorgator.party/LGplayer01/",
                "https://play.lazorgator.party/LGplayer02/",
            ],
        )

    def test_play_host_options(self):
        slots = server.build_slots(
            {
                "GATEWAY_PLAY_HOST": "play.example.test:8443",
                "GATEWAY_PLAY_SCHEME": "http",
                "GATEWAY_ACCOUNT_PREFIX": "Test",
                "GATEWAY_SLOT_COUNT": "3",
                "GATEWAY_SLOT_PATH": "/slot/{number}/",
            }
        )
        self.assertEqual(slots[2]["account"], "Test03")
        self.assertEqual(slots[2]["url"], "http://play.example.test:8443/slot/03/")

    def test_invalid_environment_is_rejected(self):
        for env in (
            {"GATEWAY_PLAY_HOST": "bad host"},
            {"GATEWAY_PLAY_HOST": "user@play.example"},
            {"GATEWAY_PLAY_HOST": "play.example/path"},
            {"GATEWAY_PLAY_HOST": "play.example:70000"},
            {"GATEWAY_PLAY_SCHEME": "javascript"},
            {"GATEWAY_SLOT_COUNT": "0"},
            {"GATEWAY_SLOT_COUNT": "100"},
            {"GATEWAY_SLOT_COUNT": "2"},
            {"GATEWAY_SLOT_PATH": "relative"},
            {"GATEWAY_SLOT_PATH": "/{password}/"},
            {"GATEWAY_SLOT_PATH": "/?x=1"},
            {"GATEWAY_SLOT_COUNT": "2", "GATEWAY_SLOT_PATH": "/{account}/../"},
            {"GATEWAY_SLOT_PATH": "/./{account}/"},
            {"GATEWAY_ACCOUNT_PREFIX": "bad prefix"},
            {"GATEWAY_ACTIVE_SLOTS": "LGplayer09"},
        ):
            with self.subTest(env=env):
                with self.assertRaises(server.ConfigError):
                    server.build_slots(env)

    def test_generated_script_escapes_markup(self):
        js = server.render_slots(
            [{"account": "</script>", "url": "https://x/", "state": None}]
        ).decode()
        self.assertNotIn("</script>", js)

    def test_grid_columns_scale_to_a_square(self):
        for count, columns in ((1, 1), (4, 2), (5, 3), (9, 3), (10, 4)):
            with self.subTest(count=count):
                slots = [
                    {"account": f"LGplayer{n:02}", "url": f"/{n}/", "state": None}
                    for n in range(count)
                ]
                self.assertEqual(self.render(slots)["list"]["--columns"], columns)

    def test_slot_links_select_shared_view_for_in_use_slots(self):
        result = self.render(
            [
                {"account": "LGplayer01", "url": "/player/1?x=1", "in_use": False},
                {
                    "account": "LGplayer02",
                    "url": "https://player.example/2?x=1#old",
                    "in_use": True,
                },
            ]
        )
        first, second = result["list"]["children"]
        self.assertEqual(first["href"], "https://gateway.example/player/1?x=1")
        self.assertEqual(second["href"], "https://player.example/2?x=1#shared")
        self.assertEqual(first["className"], "slot playable")
        self.assertEqual(second["className"], "slot occupied")
        for card in (first, second):
            self.assertEqual(card["target"], "_blank")
            self.assertEqual(card["rel"], "noopener noreferrer")
            self.assertEqual(
                card["children"][0]["children"][1]["textContent"],
                "Slot is [OPEN]" if card is first else "Slot is [IN USE]",
            )
            self.assertEqual(
                card["children"][0]["children"][1]["className"],
                "slot-status open" if card is first else "slot-status in-use",
            )
            self.assertEqual(
                card["children"][1]["children"][1]["textContent"],
                "Play" if card is first else "Watch",
            )
            self.assertEqual(
                card["children"][1]["children"][0]["textContent"],
                "🎮" if card is first else "🔎",
            )
        self.assertTrue(result["error"]["hidden"])

    def test_authenticated_slots_follow_gateway_ownership(self):
        result = self.render(
            [
                {"account": "LGplayer01", "url": "/LGplayer01/", "in_use": False},
                {"account": "LGplayer02", "url": "/LGplayer02/", "in_use": True},
                {"account": "LGplayer03", "url": "/LGplayer03/", "in_use": None},
                {"account": "LGplayer04", "url": "/LGplayer04/", "in_use": None},
            ],
            ownership={
                "ownership": {
                    "LGplayer01": "free",
                    "LGplayer02": "yours",
                    "LGplayer03": "occupied",
                    "LGplayer04": "yours",
                },
                "idle_seconds": {"LGplayer02": 74},
            },
        )
        cards = result["list"]["children"]
        self.assertEqual(
            [card["className"] for card in cards],
            ["slot playable", "slot expiring", "slot occupied", "slot occupied"],
        )
        self.assertEqual(
            [card["children"][0]["children"][1]["textContent"] for card in cards],
            [
                "Slot is [OPEN]",
                "Slot is [YOURS]",
                "Slot is [IN USE]",
                "Slot is [YOURS]",
            ],
        )
        self.assertEqual(
            [card["children"][1]["children"][0]["textContent"] for card in cards],
            ["🎮", "⏳", "🔎", "🎮"],
        )
        self.assertEqual(
            [card["children"][1]["children"][1]["textContent"] for card in cards],
            ["Play", "idle...01:14", "Watch", "Reconnect"],
        )
        self.assertTrue(
            all(card["tag"] == "button" and "href" not in card for card in cards)
        )

    def test_guest_token_initialization_reuse_and_failures(self):
        script = """
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(process.argv[1], "utf8");
async function check(initial, failure) {
  let stored = initial;
  const calls = [], timers = [];
  const token = "g".repeat(43), error = {};
  const context = {
    URL, AbortSignal: {timeout: () => ({})},
    window: {GATEWAY_AUTH_ENABLED: true, GATEWAY_SLOTS: []},
    document: {baseURI: "https://gateway/", getElementById: id => id === "slots"
      ? {style: {setProperty() {}}} : error},
    sessionStorage: {
      getItem: () => stored,
      setItem: (key, value) => {assert.equal(key, "gateway_session_token"); stored = value;},
      removeItem: () => {stored = null;},
    },
    setInterval() {}, setTimeout: fn => timers.push(fn),
    fetch: async (url, options) => {
      calls.push([url, options]);
      if (url === "/api/session/init") {
        return {ok: failure !== "http", status: failure === "http" ? 429 : 201,
          headers: {get: name => name === "Retry-After" ? "60" : null},
          json: async () => ({token: failure === "invalid" ? "bad" : token})};
      }
      return {ok: true, status: 200, json: async () => url === "/_gateway/ownership"
        ? {ownership: {}, idle_seconds: {}} : {}};
    },
  };
  vm.runInNewContext(source, context);
  await new Promise(setImmediate);
  if (failure) {
    assert.deepEqual(calls.map(call => call[0]), ["/api/session/init"]);
    assert.equal(stored, initial);
    assert.equal(error.hidden, false);
    if (failure === "http") {
      assert.match(error.textContent, /HTTP 429/);
      await timers.shift()();
      assert.equal(calls.length, 1, "polling retried initialization during Retry-After");
      assert.match(error.textContent, /try again in (59|60) seconds/);
    }
    return;
  }
  const expected = initial || token;
  assert.equal(stored, expected);
  assert.equal(calls.filter(call => call[0] === "/api/session/init").length, initial ? 0 : 1);
  if (!initial) assert.equal(calls[0][1].method, "POST");
  assert.ok(calls.filter(call => call[0] !== "/api/session/init")
    .every(call => call[1].headers.Authorization === "Bearer " + expected));
  await timers.shift()();
  await context.window.gatewayFetch("/_gateway/slots/LGplayer01/join", {
    method: "POST", headers: {"Content-Type": "application/json"}, body: '{"intent":"play"}',
  });
  assert.equal(calls.at(-1)[1].headers.Authorization, "Bearer " + expected);
  assert.equal(calls.at(-1)[1].headers["Content-Type"], "application/json");
  await assert.rejects(() => context.window.gatewayFetch("https://evil.test/api"));
  assert.equal(calls.filter(call => call[0] === "/api/session/init").length, initial ? 0 : 1);
}
(async () => {
  await check(null, null);
  await check("s".repeat(43), null);
  await check(null, "http");
  await check(null, "invalid");
})().catch(error => {console.error(error); process.exitCode = 1;});
"""
        subprocess.run(
            ["node", "-e", script, str(LANDING / "page.js")],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_authenticated_joins_are_explicit_and_fail_closed(self):
        script = """
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.style = {setProperty() {}}; }
  append(...items) { this.children.push(...items); }
  setAttribute(name, value) { this[name] = value; }
  removeAttribute(name) { delete this[name]; }
  addEventListener(name, callback) { this[name] = callback; }
}
const list = new Element("div"), error = new Element("p"), timers = [], calls = [], navigations = [];
let now = Date.now(), tick;
const slots = [1, 2, 3, 4].map(n => ({account: `player${n}`, url: `/player${n}/`, in_use: true}));
let ownership = {
  ownership: {player1: "free", player2: "yours", player3: "occupied", player4: "unknown"},
  idle_seconds: {player2: 30},
};
let occupancy = Object.fromEntries(slots.map(slot => [slot.account, slot.in_use]));
let joinResult = {role: "controller", stream_path: "/player1/"};
let joinStatus = 200, ownershipStatus = 200, occupancyFails = false;
let pendingJoin;
const context = {
  URL, AbortSignal: {timeout: () => ({})},
  sessionStorage: {getItem: () => "t".repeat(43), removeItem() {}},
  Date: class extends Date { static now() { return now; } },
  window: {GATEWAY_AUTH_ENABLED: true, GATEWAY_SLOTS: slots,
    location: {origin: "https://gateway", assign: value => navigations.push(value)}},
  document: {baseURI: "https://gateway/", getElementById: id => id === "slots" ? list : error,
    createElement: tag => new Element(tag)},
  setTimeout: callback => timers.push(callback),
  setInterval: (callback, delay) => { assert.equal(delay, 1000); tick = callback; },
  fetch: async (url, options) => {
    calls.push([url, options]);
    if (url === "/_gateway/ownership") {
      return {ok: ownershipStatus === 200, status: ownershipStatus, json: async () => ownership};
    }
    if (url === "/_gateway/occupancy") {
      if (occupancyFails) throw Error("offline");
      return {ok: true, json: async () => occupancy};
    }
    if (pendingJoin) await pendingJoin;
    return {ok: joinStatus === 200, status: joinStatus, json: async () => joinResult};
  },
};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);
const cards = list.children;
const labels = () => cards.map(card => card.children[0].children[1].textContent);
const actions = () => cards.map(card => card.children[1].children[1].textContent);
const refresh = async () => { await timers.shift()(); };
const join = async index => cards[index].click();
setImmediate(() => (async () => {
  assert.deepEqual(calls.map(call => call[0]), ["/_gateway/ownership", "/_gateway/occupancy"]);
  assert.deepEqual(labels(), ["Slot is [OPEN]", "Slot is [YOURS]", "Slot is [IN USE]", "Slot is [UNKNOWN]"]);
  assert.deepEqual(actions(), ["Play", "idle...00:30", "Watch", "Unavailable"]);
  now += 1000;
  tick();
  assert.equal(actions()[1], "idle...00:29");
  assert.deepEqual(cards.map(card => card.disabled), [false, false, false, true]);
  assert.equal(calls[1][1].credentials, "same-origin");
  assert.ok(cards.every(card => card.tag === "button" && !card.href));
  await join(3);
  assert.equal(calls.length, 2);

  await join(0);
  assert.equal(calls[2][0], "/_gateway/slots/player1/join");
  assert.equal(calls[2][1].method, "POST");
  assert.equal(calls[2][1].credentials, "same-origin");
  assert.equal(calls[2][1].headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(calls[2][1].body), {intent: "play"});
  assert.equal(navigations.pop(), "https://gateway/player1/");

  joinResult = {role: "controller", stream_path: "/player2/"};
  await join(1);
  assert.deepEqual(JSON.parse(calls.at(-1)[1].body), {intent: "play"});
  assert.equal(navigations.pop(), "https://gateway/player2/");
  joinResult = {role: "viewer", stream_path: "/player3/"};
  await join(2);
  assert.deepEqual(JSON.parse(calls.at(-1)[1].body), {intent: "watch"});
  assert.equal(navigations.pop(), "https://gateway/player3/");

  occupancyFails = true;
  await refresh();
  assert.deepEqual(labels(), ["Slot is [OPEN]", "Slot is [YOURS]", "Slot is [IN USE]", "Slot is [UNKNOWN]"]);
  occupancyFails = false;
  occupancy = {player1: false, player2: true, player3: null};
  await refresh();
  assert.deepEqual(labels(), ["Slot is [OPEN]", "Slot is [YOURS]", "Slot is [IN USE]", "Slot is [UNKNOWN]"]);
  occupancy = {player1: "invalid"};
  await refresh();
  assert.deepEqual(labels(), ["Slot is [OPEN]", "Slot is [YOURS]", "Slot is [IN USE]", "Slot is [UNKNOWN]"]);
  ownershipStatus = 503;
  occupancy = Object.fromEntries(slots.map(slot => [slot.account, slot.in_use]));
  await refresh();
  assert.deepEqual(labels(), Array(4).fill("Slot is [UNKNOWN]"));
  assert.ok(cards.every(card => card.disabled));
  const count = calls.length;
  await join(0);
  assert.equal(calls.length, count);
  ownershipStatus = 200;
  ownership = {ownership: {player1: "unexpected"}, idle_seconds: {}};
  await refresh();
  assert.ok(cards.every(card => card.disabled));
  ownership = {
    ownership: {player1: "free", player2: "yours", player3: "occupied"},
    idle_seconds: {player2: 30},
  };
  await refresh();
  assert.equal(cards[3].disabled, true);

  joinStatus = 409;
  await join(2);
  assert.equal(cards[2].disabled, true);
  assert.equal(navigations.length, 0);
  await refresh();
  joinStatus = 200;
  joinResult = {role: "viewer", stream_path: "https://evil.example/player3/"};
  await join(2);
  assert.equal(cards[2].disabled, true);
  assert.equal(navigations.length, 0);
  await refresh();
  let release;
  pendingJoin = new Promise(resolve => { release = resolve; });
  joinResult = {role: "viewer", stream_path: "/player3/"};
  const first = join(2);
  await join(2);
  assert.equal(calls.filter(call => call[0] === "/_gateway/slots/player3/join").length, 4);
  assert.equal(cards[2].disabled, true);
  release();
  await first;
  assert.equal(navigations.pop(), "https://gateway/player3/");
  pendingJoin = null;
  ownershipStatus = 401;
  await refresh();
  assert.ok(cards.every(card => card.disabled));
  assert.equal(navigations.length, 0);
})().catch(error => { console.error(error); process.exitCode = 1; }));
"""
        subprocess.run(
            ["node", "-e", script, str(LANDING / "page.js")],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_parked_slot_shows_starting_until_join_succeeds_or_fails(self):
        script = """
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.style = {setProperty() {}}; }
  append(...items) { this.children.push(...items); }
  setAttribute(name, value) { this[name] = value; }
  removeAttribute(name) { delete this[name]; }
  addEventListener(name, callback) { this[name] = callback; }
}
const list = new Element("div"), error = new Element("p"), navigations = [];
let joins = [];
let replies = [];
let clock = Date.now();
const context = {
  URL, AbortSignal: {timeout: () => ({})},
  Date: class extends Date { static now() { return clock; } },
  sessionStorage: {getItem: () => "t".repeat(43), removeItem() {}},
  window: {GATEWAY_AUTH_ENABLED: true, GATEWAY_SLOTS: [{account: "player1", url: "/player1/"}],
    location: {origin: "https://gateway", assign: value => navigations.push(value)}},
  document: {baseURI: "https://gateway/", getElementById: id => id === "slots" ? list : error,
    createElement: tag => new Element(tag)},
  setTimeout: (callback, delay) => { if (delay > 0 && delay <= 2000) { clock += 400000; callback(); } },
  setInterval() {},
  fetch: async url => {
    if (url === "/_gateway/ownership") {
      return {ok: true, status: 200, json: async () => ({ownership: {player1: "parked"}, idle_seconds: {}})};
    }
    if (url === "/_gateway/occupancy") return {ok: true, status: 200, json: async () => ({})};
    joins.push(url);
    const [status, body] = replies.shift();
    return {ok: status === 200, status, json: async () => body};
  },
};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);
const card = list.children[0];
const text = index => card.children[index].children[1].textContent;
setImmediate(() => (async () => {
  assert.equal(text(0), "Slot is [PARKED]");
  assert.equal(text(1), "Resume");
  assert.equal(card.disabled, false);
  const started = clock;
  const serverTime = clock - 86400000;
  const pending = {state: "starting", wake_deadline: String(serverTime + 3630000), server_time: String(serverTime)};
  replies = [[202, pending], [202, pending],
    [200, {role: "controller", stream_path: "/player1/"}]];
  await card.click();
  assert.equal(joins.length, 3);
  assert.ok(clock > started + 600000);
  assert.equal(navigations.pop(), "https://gateway/player1/");
  replies = [[202, pending], [503, {state: "limit"}]];
  await card.click();
  assert.equal(navigations.length, 0);
  assert.match(card.children[0].children[2].textContent, /Too many slots/);
})().catch(error => { console.error(error); process.exitCode = 1; }));
"""
        subprocess.run(
            ["node", "-e", script, str(LANDING / "page.js")],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_lifecycle_alone_does_not_claim_viewer_occupancy(self):
        for state in (
            None,
            "starting",
            "ready",
            "stopping",
            "failed",
            "reconnect_grace",
        ):
            with self.subTest(state=state):
                result = self.render(
                    [{"account": "LGplayer01", "url": "/player/01/", "state": state}]
                )
                card = result["list"]["children"][0]
                self.assertEqual(
                    card["children"][0]["children"][1]["textContent"],
                    "Slot is [UNKNOWN]",
                )
                self.assertEqual(
                    card["children"][0]["children"][1]["className"],
                    "slot-status unknown",
                )
                self.assertEqual(
                    card["children"][1]["children"][1]["textContent"], "Open player"
                )
                self.assertEqual(card["href"], "https://gateway.example/player/01/")
                self.assertEqual(card["tag"], "a")
                self.assertTrue(result["error"]["hidden"])

    def test_slot_status_styles_are_bold_green_and_red(self):
        css = (LANDING / "style.css").read_text()
        self.assertRegex(css, r"\.slot-status \{[^}]*font-weight: 800;")
        self.assertIn(".slot-status.open { color: #54ed91; }", css)
        self.assertIn(".slot-status.in-use { color: #ff5261; }", css)
        self.assertIn(".slot.playable { background: #19452d; }", css)
        self.assertIn(".slot.occupied { background: #302808; }", css)
        self.assertIn(
            ".slot.expiring { animation: slot-expiring 1.2s ease-in-out infinite alternate; }",
            css,
        )
        self.assertIn("@keyframes slot-expiring", css)
        self.assertIn(".slot.expiring { animation: none; background: #66551a; }", css)
        self.assertGreater(
            css.index(".slot.expiring { animation: none"),
            css.index("@keyframes slot-expiring"),
        )

    def test_slot_action_group_stacks_within_forty_percent_of_button(self):
        css = (LANDING / "style.css").read_text()
        self.assertRegex(
            css,
            r"\.slot-action-group \{[^}]*flex-direction: column;[^}]*"
            r"max-width: 40%;[^}]*text-align: center;",
        )
        self.assertRegex(css, r"\.slot-action \{[^}]*overflow-wrap: anywhere;")

    def test_invalid_configuration_is_not_linked(self):
        result = self.render(
            [
                {"account": "invalid", "url": "javascript:alert(1)", "state": None},
                {
                    "account": "invalid",
                    "url": "https://user@example.com/",
                    "state": "ready",
                },
                {"account": "invalid", "url": ""},
                {"account": "<img src=x>", "url": "/", "state": None},
            ]
        )
        self.assertFalse(result["error"]["hidden"])
        self.assertEqual(len(result["list"]["children"]), 1)
        self.assertEqual(
            result["list"]["children"][0]["children"][0]["children"][0]["textContent"],
            "<img src=x>",
        )
        for slots in ([], None):
            with self.subTest(slots=slots):
                self.assertFalse(self.render(slots)["error"]["hidden"])


if __name__ == "__main__":
    unittest.main()
