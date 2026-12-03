import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[1]
NONCE = "a" * 32
OTHER_NONCE = "b" * 32

FAKE_DOCKER = r"""#!__PYTHON__
import json, os, re, sys, time
state_dir = os.environ["STATE"]
path = os.path.join(state_dir, "docker.json")
data = json.load(open(path)) if os.path.exists(path) else {"containers": {}, "volumes": {}}
args = sys.argv[1:]
with open(os.path.join(state_dir, "events"), "a") as log:
    log.write(" ".join(args) + "\n")

def save():
    json.dump(data, open(path, "w"))

def name_of(ident):
    return ident[3:] if ident.startswith("id-") else ident

def labels_of(values):
    labels = {}
    for index, value in enumerate(values):
        if value == "--label":
            key, _, label = values[index + 1].partition("=")
            labels[key] = label
    return labels

def flag(name):
    return os.path.exists(os.path.join(state_dir, name))

cmd = args[0] if args else ""
sub = args[1] if len(args) > 1 else ""
if cmd in ("info", "pull") or (cmd == "network" and sub == "inspect"):
    sys.exit(0)
if cmd == "image":
    print("sha256:image")
elif cmd == "container" and sub == "ls":
    wanted = next((a[len("name=^/"):-1] for a in args if a.startswith("name=^/")), None)
    fmt = args[args.index("--format") + 1]
    for name, container in sorted(data["containers"].items()):
        if wanted is not None and name != wanted:
            continue
        state = {"running": "running", "paused": "paused"}.get(container["status"], "exited")
        print("id-" + name if fmt == "{{.ID}}" else name if fmt == "{{.Names}}" else f"{name} {state}")
elif cmd == "inspect":
    container = data["containers"][name_of(args[-1])]
    match = re.search(r'Labels "([^"]+)"', args[2])
    if match:
        print(container["labels"].get(match.group(1), ""))
    elif ".State.Running" in args[2]:
        print("true" if container["status"] in ("running", "paused") else "false")
elif cmd == "volume":
    if sub == "ls":
        volume = args[3][len("name=^"):-1]
        if volume in data["volumes"]:
            print(volume)
    elif sub == "inspect":
        key = re.search(r'Labels "([^"]+)"', args[3]).group(1)
        print(data["volumes"][args[-1]].get(key, ""))
    elif sub == "create":
        data["volumes"][args[-1]] = labels_of(args)
        save()
elif cmd == "run":
    if "--rm" not in args:
        name = args[args.index("--name") + 1]
        data["containers"][name] = {"status": "running", "labels": labels_of(args), "restarts": 0}
        save()
elif cmd in ("rm", "start", "stop", "kill", "pause", "unpause"):
    name = name_of(args[-1])
    if flag("fail-" + cmd):
        sys.exit(1)
    container = data["containers"][name]
    if cmd == "rm":
        del data["containers"][name]
    elif cmd == "start":
        container["status"] = "running"
        container["restarts"] += 1
    elif cmd in ("stop", "kill"):
        container["status"] = "exited"
    elif cmd == "pause":
        assert container["status"] == "running"
        container["status"] = "paused"
    else:
        container["status"] = "running"
    save()
elif cmd == "exec":
    name = name_of(args[1])
    container = data["containers"][name]
    slot = name[-2:]
    mode_file = lambda prefix, default: (
        open(os.path.join(state_dir, prefix + slot)).read().strip()
        if flag(prefix + slot) else default)
    if "api/sessions" in " ".join(args):
        mode = mode_file("occupancy-", "empty")
        if mode == "slow":
            time.sleep(2)
            mode = "error"
        if container["status"] != "running" or mode == "error":
            sys.exit(1)
        print({"occupied": '{"sessions":[{"id":"1"}]}', "empty": '{"sessions":[]}'}.get(mode, "nope"))
    else:
        mode = mode_file("health-", "ok")
        ok = container["status"] == "running" and (
            mode == "ok" or (mode == "after-restart" and container["restarts"] > 0))
        sys.exit(0 if ok else 1)
"""

# Each sleep is one scripted tick: it records the world, applies the next step
# and advances the fake clock; it ends the manager when the steps run out.
FAKE_SLEEP = r"""#!__PYTHON__
import json, os, sys, time
state_dir = os.environ["STATE"]
control = os.environ["GATEWAY_CONTROL_DIR"]
steps = json.load(open(os.path.join(state_dir, "steps.json")))
index_file = os.path.join(state_dir, "step")
index = int(open(index_file).read()) if os.path.exists(index_file) else 0
now_file = os.path.join(state_dir, "now")
now = int(open(now_file).read())
docker_path = os.path.join(state_dir, "docker.json")
docker = json.load(open(docker_path))
snapshot = {"containers": {n: c["status"] for n, c in docker["containers"].items()}, "states": {}, "wall": time.monotonic()}
snapshot["waking"] = {}
waking_path = os.path.join(os.environ["GATEWAY_MANAGER_STATE_DIR"], "waking")
if os.path.isdir(waking_path):
    for name in os.listdir(waking_path):
        snapshot["waking"][name] = open(os.path.join(waking_path, name)).read().strip()
state_path = os.path.join(control, "state")
if os.path.isdir(state_path):
    for name in os.listdir(state_path):
        if not name.endswith(".tmp"):
            snapshot["states"][name] = open(os.path.join(state_path, name)).read().strip()
with open(os.path.join(state_dir, "snapshots"), "a") as out:
    out.write(json.dumps(snapshot) + "\n")
if index >= len(steps):
    sys.exit(23)
step = steps[index]
open(index_file, "w").write(str(index + 1))
now += step.get("advance", 5)
open(now_file, "w").write(str(now))
for slot, mode in step.get("occupancy", {}).items():
    open(os.path.join(state_dir, "occupancy-" + slot), "w").write(mode)
for slot, mode in step.get("health", {}).items():
    open(os.path.join(state_dir, "health-" + slot), "w").write(mode)
for slot in step.get("lease", []):
    lease = os.path.join(control, "lease", "LGplayer" + slot)
    open(lease, "w").close()
    os.utime(lease, (now, now))
for name, nonce in step.get("wake", {}).items():
    target = os.path.join(control, "wake", name)
    if nonce == "symlink":
        os.symlink("/etc/passwd", target)
    else:
        open(target, "w").write(nonce)
for name, labels in step.get("relabel", {}).items():
    docker["containers"][name]["labels"].update(labels)
    json.dump(docker, open(docker_path, "w"))
for name in step.get("remove", []):
    del docker["containers"][name]
    json.dump(docker, open(docker_path, "w"))
for name in step.get("exit", []):
    docker["containers"][name]["status"] = "exited"
    json.dump(docker, open(docker_path, "w"))
for slot in step.get("parked", []):
    parked = os.path.join(os.environ["GATEWAY_MANAGER_STATE_DIR"], "parked")
    os.makedirs(parked, exist_ok=True)
    open(os.path.join(parked, slot), "w").close()
"""

FAKE_DATE = '#!/bin/sh\ncat "$STATE/now"\n'
FAKE_STAT = r"""#!__PYTHON__
import os, sys
print(int(os.stat(sys.argv[-1]).st_mtime))
"""


class ManagerLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        script = (ROOT / "manager/slot-manager.sh").read_text()
        script = script.replace(
            "/run/gateway-lock/manager.lock", str(self.root / "lock")
        )
        script = script.replace(
            "/run/gateway-lock/startup-generation", str(self.root / "generation")
        )
        script = script.replace("/opt/gateway/seccomp.json", str(self.root / "seccomp"))
        (self.root / "manager.sh").write_text(script)
        (self.root / "seccomp").write_text("{}")
        for name, body in (
            ("docker", FAKE_DOCKER),
            ("sleep", FAKE_SLEEP),
            ("date", FAKE_DATE),
            ("stat", FAKE_STAT),
        ):
            file = self.root / name
            file.write_text(body.replace("__PYTHON__", sys.executable))
            file.chmod(0o755)
        (self.root / "now").write_text("1000000")
        self.control = self.root / "control"
        self.env = {
            **os.environ,
            "PATH": f"{self.root}:{os.environ['PATH']}",
            "STATE": str(self.root),
            "GATEWAY_DEPLOYMENT_ID": "gatewaytest",
            "GATEWAY_PLAY_HOST": "play.example.org",
            "BYOND_SERVER": "tgstation:1337",
            "GATEWAY_IMAGE_POLICY": "local",
            "GATEWAY_PLAYER_IMAGE": "player:local",
            "GATEWAY_CLIENT_AUTH": "true",
            "GATEWAY_SELKIES_MASTER_SECRET": "k" * 48,
            "GATEWAY_SLOT_COUNT": "2",
            "GATEWAY_PAUSE_IDLE_SECONDS": "60",
            "GATEWAY_CONTROL_DIR": str(self.control),
            "GATEWAY_MANAGER_STATE_DIR": str(self.root / "private"),
        }

    def run_manager(self, steps, **overrides):
        (self.root / "steps.json").write_text(json.dumps(steps))
        for name in ("step", "fail-start"):
            (self.root / name).unlink(missing_ok=True)
        (self.root / "snapshots").write_text("")
        (self.root / "events").write_text("")
        result = subprocess.run(
            ["sh", str(self.root / "manager.sh")],
            env={**self.env, **overrides},
            capture_output=True,
            text=True,
            timeout=120,
        )
        snapshots = [
            json.loads(line)
            for line in (self.root / "snapshots").read_text().splitlines()
        ]
        events = (self.root / "events").read_text().splitlines()
        return result, snapshots, events

    def state(self, snapshot, slot):
        return snapshot["states"].get(f"LGplayer{slot}", "").split()

    def status(self, snapshot, slot):
        return snapshot["containers"][f"gatewaytest-player{slot}"]

    def idle_then_pause(self):
        # The first pass records idleness; a later one pauses after 60 seconds.
        return [{"advance": 30}] * 4

    def pausing_snapshots(self):
        _, snapshots, _ = self.run_manager(self.idle_then_pause())
        self.assertEqual(self.status(snapshots[-1], "01"), "paused")
        return snapshots

    def test_pauses_only_idle_slots_and_never_occupied_or_unknown(self):
        steps = [
            {
                "advance": 30,
                "occupancy": {
                    "01": "occupied",
                    "02": "error",
                    "03": "garbage",
                    "04": "empty",
                },
            },
            {"advance": 30, "lease": ["04"]},
            {"advance": 30, "lease": ["04"]},
            {"advance": 30, "lease": ["04"]},
            {"advance": 5},
        ]
        result, snapshots, events = self.run_manager(steps, GATEWAY_SLOT_COUNT="5")
        self.assertEqual(result.returncode, 23, result.stderr)
        for slot in ("01", "02", "03", "04"):
            self.assertEqual(self.status(snapshots[-1], slot), "running", slot)
        self.assertEqual(self.status(snapshots[-1], "05"), "paused")
        self.assertEqual(
            [event for event in events if event.startswith("pause ")],
            ["pause id-gatewaytest-player05"],
        )
        self.assertEqual(self.state(snapshots[-1], "05"), ["paused"])
        self.assertNotIn("k" * 8, " ".join(events))

    def test_idle_clock_restarts_when_a_viewer_appears(self):
        steps = [
            {"advance": 30},
            {"advance": 25, "occupancy": {"01": "occupied", "02": "occupied"}},
            {"advance": 25, "occupancy": {"01": "empty", "02": "empty"}},
            {"advance": 25},
            {"advance": 5},
        ]
        _, _, events = self.run_manager(steps)
        self.assertFalse(any(event.startswith("pause ") for event in events))

    def test_request_resumes_one_slot_once_when_healthy(self):
        steps = self.idle_then_pause() + [
            {"wake": {"LGplayer01": NONCE}, "health": {"01": "fail"}},
            {"wake": {"LGplayer01": NONCE}},
            {"advance": 5},
            {"health": {"01": "ok"}},
            {"advance": 5},
        ]
        result, snapshots, events = self.run_manager(steps)
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertEqual(
            [event for event in events if event.startswith("unpause ")],
            ["unpause id-gatewaytest-player01"],
        )
        self.assertEqual(self.state(snapshots[-1], "01"), ["running"])
        self.assertEqual(self.status(snapshots[-1], "02"), "paused")
        self.assertFalse(list((self.control / "wake").iterdir()))

    def test_resume_respects_the_active_slot_limit(self):
        steps = self.idle_then_pause() + [
            {"wake": {"LGplayer01": NONCE}},
            {"advance": 5},
            {"wake": {"LGplayer02": OTHER_NONCE}},
            {"advance": 5},
        ]
        _, snapshots, events = self.run_manager(steps, GATEWAY_MAX_ACTIVE_SLOTS="1")
        self.assertEqual(
            [event for event in events if event.startswith("unpause ")],
            ["unpause id-gatewaytest-player01"],
        )
        self.assertEqual(self.state(snapshots[-1], "02"), ["limit", OTHER_NONCE])
        self.assertEqual(self.status(snapshots[-1], "02"), "paused")

    def test_absent_wake_preserves_starting_and_obeys_capacity(self):
        steps = self.idle_then_pause() + [
            {
                "remove": ["gatewaytest-player01", "gatewaytest-player02"],
                "wake": {"LGplayer01": NONCE, "LGplayer02": OTHER_NONCE},
                "health": {"01": "fail"},
            },
            {"advance": 5},
            {"advance": 6},
        ]
        result, snapshots, _ = self.run_manager(
            steps, GATEWAY_MAX_ACTIVE_SLOTS="1", GATEWAY_WAKE_TIMEOUT_SECONDS="10"
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertEqual(self.state(snapshots[-3], "01"), ["starting", NONCE])
        self.assertEqual(self.state(snapshots[-3], "02"), ["limit", OTHER_NONCE])
        self.assertNotIn("gatewaytest-player02", snapshots[-1]["containers"])
        self.assertEqual(self.state(snapshots[-1], "01"), ["failed", NONCE])
        self.assertEqual(self.status(snapshots[-1], "01"), "exited")

    def test_slow_occupancy_queries_do_not_delay_other_slots_serially(self):
        for number in range(1, 7):
            (self.root / f"occupancy-{number:02}").write_text("slow")
        result, snapshots, _ = self.run_manager(
            [{"advance": 5, "wake": {"LGplayer01": NONCE}}],
            GATEWAY_SLOT_COUNT="6",
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertLess(snapshots[-1]["wall"] - snapshots[-2]["wall"], 8)
        self.assertEqual(len(snapshots[-1]["states"]), 6)
        self.assertFalse(list((self.control / "wake").iterdir()))

    def test_recreation_during_wake_keeps_original_deadline(self):
        steps = (
            self.idle_then_pause()
            + [{"wake": {"LGplayer01": NONCE}, "health": {"01": "fail"}}]
            + [
                {
                    "relabel": {
                        "gatewaytest-player01": {
                            "io.tgstation-gateway.settings": "changed"
                        }
                    }
                }
            ]
            + [{"advance": 5}] * 12
        )
        result, snapshots, events = self.run_manager(
            steps, GATEWAY_WAKE_TIMEOUT_SECONDS="300"
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertIn("rm -f id-gatewaytest-player01", events)
        markers = [s["waking"]["01"].split() for s in snapshots if "01" in s["waking"]]
        self.assertGreater(len(markers), 2)
        self.assertEqual({marker[1] for marker in markers}, {markers[0][1]})
        self.assertEqual(self.state(snapshots[-1], "01"), ["starting", NONCE])

    def test_missing_leased_slot_recovers_through_capacity_checked_wake(self):
        steps = [
            {
                "remove": ["gatewaytest-player01"],
                "lease": ["01"],
                "health": {"01": "fail"},
            }
        ] + [{"lease": ["01"], "advance": 5}] * 12
        result, snapshots, events = self.run_manager(
            steps, GATEWAY_SLOT_COUNT="1", GATEWAY_WAKE_TIMEOUT_SECONDS="300"
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertGreaterEqual(sum(event.startswith("run -d") for event in events), 2)
        self.assertEqual(self.status(snapshots[-1], "01"), "running")
        self.assertEqual(self.state(snapshots[-1], "01")[0], "starting")

    def test_leased_recovery_adopts_a_join_nonce_and_keeps_its_deadline(self):
        steps = (
            [
                {
                    "remove": ["gatewaytest-player01"],
                    "lease": ["01"],
                    "health": {"01": "fail"},
                }
            ]
            + [{"lease": ["01"], "advance": 5}] * 11
            + [{"wake": {"LGplayer01": NONCE}}, {"advance": 5}]
        )
        result, snapshots, _ = self.run_manager(
            steps, GATEWAY_SLOT_COUNT="1", GATEWAY_WAKE_TIMEOUT_SECONDS="300"
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        markers = [s["waking"]["01"].split() for s in snapshots if "01" in s["waking"]]
        self.assertEqual(markers[0][0], "0" * 32)
        self.assertEqual(markers[-1][0], NONCE)
        self.assertEqual(markers[0][1], markers[-1][1])
        self.assertEqual(self.state(snapshots[-1], "01"), ["starting", NONCE])

    def test_missing_leased_slot_does_not_exceed_capacity(self):
        steps = [{"remove": ["gatewaytest-player01"], "lease": ["01"]}] + [
            {"lease": ["01"], "advance": 5}
        ] * 11
        result, snapshots, _ = self.run_manager(steps, GATEWAY_MAX_ACTIVE_SLOTS="1")
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertNotIn("gatewaytest-player01", snapshots[-1]["containers"])
        self.assertEqual(self.state(snapshots[-1], "01")[0], "limit")

    def test_failed_leased_recovery_retries_after_readiness_returns(self):
        steps = (
            [
                {
                    "remove": ["gatewaytest-player01"],
                    "lease": ["01"],
                    "health": {"01": "fail"},
                }
            ]
            + [{"lease": ["01"], "advance": 5}] * 20
            + [{"lease": ["01"], "health": {"01": "ok"}, "advance": 5}]
            + [{"lease": ["01"], "advance": 5}] * 12
        )
        result, snapshots, events = self.run_manager(
            steps, GATEWAY_SLOT_COUNT="1", GATEWAY_WAKE_TIMEOUT_SECONDS="10"
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertIn("start id-gatewaytest-player01", events)
        self.assertEqual(self.state(snapshots[-1], "01"), ["running"])

    def test_absent_wake_clears_parked_marker_after_recreation(self):
        steps = (
            self.idle_then_pause()
            + [
                {
                    "remove": ["gatewaytest-player01"],
                    "parked": ["01"],
                    "wake": {"LGplayer01": NONCE},
                },
                {"advance": 5},
                {"exit": ["gatewaytest-player01"]},
            ]
            + [{"advance": 5}] * 11
        )
        result, snapshots, events = self.run_manager(steps, GATEWAY_SLOT_COUNT="1")
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertIn("start id-gatewaytest-player01", events)
        self.assertEqual(self.status(snapshots[-1], "01"), "running")

    def test_unhealthy_resume_fails_stays_parked_and_can_be_retried(self):
        steps = (
            self.idle_then_pause()
            + [{"wake": {"LGplayer01": NONCE}, "health": {"01": "fail"}}]
            + [{"advance": 6}] * 12
        )
        result, snapshots, events = self.run_manager(
            steps, GATEWAY_WAKE_TIMEOUT_SECONDS="10"
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertIn("falling back to stop/start", result.stderr)
        self.assertEqual(self.state(snapshots[-1], "01"), ["failed", NONCE])
        self.assertEqual(self.status(snapshots[-1], "01"), "exited")
        self.assertEqual(events.count("start id-gatewaytest-player01"), 1)

        (self.root / "health-01").write_text("ok")
        retry = [{"wake": {"LGplayer01": OTHER_NONCE}}, {"advance": 5}]
        _, snapshots, _ = self.run_manager(retry)
        self.assertEqual(self.state(snapshots[-1], "01"), ["running"])

    def test_unpause_that_needs_a_restart_recovers_through_fallback(self):
        steps = (
            self.idle_then_pause()
            + [
                {"wake": {"LGplayer01": NONCE}, "health": {"01": "after-restart"}},
            ]
            + [{"advance": 6}] * 8
        )
        _, snapshots, events = self.run_manager(
            steps, GATEWAY_WAKE_TIMEOUT_SECONDS="30"
        )
        self.assertIn("stop -t 10 id-gatewaytest-player01", events)
        self.assertIn("start id-gatewaytest-player01", events)
        self.assertEqual(self.state(snapshots[-1], "01"), ["running"])

    def test_long_paused_container_is_stopped_and_started_on_demand(self):
        steps = (
            self.idle_then_pause()
            + [{"advance": 70}]
            + [{"advance": 5}] * 11
            + [{"wake": {"LGplayer01": NONCE}}, {"advance": 5}]
        )
        result, snapshots, events = self.run_manager(
            steps, GATEWAY_STOP_PAUSED_SECONDS="60"
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        stopped = next(
            i for i, s in enumerate(snapshots) if self.status(s, "01") == "exited"
        )
        self.assertEqual(self.status(snapshots[stopped + 11], "01"), "exited")
        self.assertEqual(self.status(snapshots[-1], "01"), "running")
        self.assertEqual(self.state(snapshots[-1], "01"), ["running"])

    def test_invalid_requests_and_unowned_containers_are_refused(self):
        steps = self.idle_then_pause() + [
            {
                "wake": {
                    "LGplayer01": "not-a-nonce",
                    "LGplayer09": NONCE,
                    "LGplayer02": "symlink",
                }
            },
            {"advance": 5},
            {
                "relabel": {
                    "gatewaytest-player01": {"io.tgstation-gateway.deployment": "other"}
                },
                "wake": {"LGplayer01": NONCE},
            },
            {"advance": 5},
        ]
        result, snapshots, events = self.run_manager(steps)
        self.assertFalse(any(event.startswith("unpause ") for event in events))
        self.assertIn("Refusing to modify unowned container", result.stderr)
        self.assertEqual(self.state(snapshots[-1], "01"), ["failed", NONCE])
        self.assertFalse(list((self.control / "wake").iterdir()))

    def test_manager_restart_recreates_players_and_clears_parked_state(self):
        self.pausing_snapshots()
        result, snapshots, events = self.run_manager([{"advance": 5}])
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertEqual(sum(event.startswith("rm -f ") for event in events), 2)
        self.assertEqual(set(snapshots[-1]["containers"].values()), {"running"})
        self.assertFalse(any(event.startswith("volume rm") for event in events))

    def test_invalid_settings_fail_before_docker_is_used(self):
        for overrides, message in (
            ({"GATEWAY_CLIENT_AUTH": "false"}, "requires GATEWAY_CLIENT_AUTH=true"),
            ({"GATEWAY_PAUSE_IDLE_SECONDS": "30"}, "at least 60"),
            ({"GATEWAY_PAUSE_IDLE_SECONDS": "x"}, "non-negative integer"),
            (
                {
                    "GATEWAY_PAUSE_IDLE_SECONDS": "0",
                    "GATEWAY_STOP_PAUSED_SECONDS": "90",
                },
                "GATEWAY_STOP_PAUSED_SECONDS",
            ),
            ({"GATEWAY_MAX_ACTIVE_SLOTS": "3"}, "GATEWAY_MAX_ACTIVE_SLOTS"),
            ({"GATEWAY_WAKE_TIMEOUT_SECONDS": "5"}, "GATEWAY_WAKE_TIMEOUT_SECONDS"),
        ):
            with self.subTest(overrides=overrides):
                result, _, events = self.run_manager([], **overrides)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(events, [])

    def test_pausing_is_disabled_by_default(self):
        result, _, events = self.run_manager(
            [{"advance": 100}] * 3, GATEWAY_PAUSE_IDLE_SECONDS="0"
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertFalse(any(event.startswith(("pause ", "exec ")) for event in events))
        self.assertFalse(self.control.exists())

    def test_disabled_pausing_ignores_old_parked_markers(self):
        result, snapshots, events = self.run_manager(
            [{"exit": ["gatewaytest-player01"], "parked": ["01"]}]
            + [{"advance": 5}] * 11,
            GATEWAY_SLOT_COUNT="1",
            GATEWAY_PAUSE_IDLE_SECONDS="0",
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertIn("start id-gatewaytest-player01", events)
        self.assertEqual(self.status(snapshots[-1], "01"), "running")

    @unittest.skipUnless(
        os.environ.get("GATEWAY_TEST_MANAGER_IMAGE"),
        "set GATEWAY_TEST_MANAGER_IMAGE to the built manager image",
    )
    def test_gateway_manager_shared_volume_handoff(self):
        image = os.environ["GATEWAY_TEST_MANAGER_IMAGE"]
        self.root.chmod(0o755)
        fixture = self.root / "fixture"
        fixture.mkdir(mode=0o777)
        fixture.chmod(0o777)
        control = self.root / "shared-control"
        control.mkdir(mode=0o777)
        control.chmod(0o777)
        lock = self.root / "shared-lock"
        lock.mkdir(mode=0o777)
        lock.chmod(0o777)
        exchange = self.root / "exchange"
        exchange.mkdir(mode=0o777)
        exchange.chmod(0o777)
        docker = fixture / "docker"
        docker.write_text(FAKE_DOCKER.replace("__PYTHON__", "/usr/bin/python3"))
        docker.chmod(0o755)
        health = fixture / "health-01"
        health.write_text("fail")
        health.chmod(0o666)
        binary = self.root / "auth.test"
        subprocess.run(
            ["go", "test", "-c", "-o", str(binary), "./auth"],
            cwd=ROOT,
            env={**os.environ, "CGO_ENABLED": "0"},
            check=True,
        )
        binary.chmod(0o755)
        name = "gateway-handoff-" + uuid.uuid4().hex[:12]
        self.addCleanup(
            lambda: subprocess.run(
                ["docker", "rm", "-f", name], capture_output=True, check=False
            )
        )
        command = [
            "docker",
            "run",
            "-d",
            "--name",
            name,
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "-v",
            f"{fixture}:/fixture",
            "-v",
            f"{control}:/control",
            "-v",
            f"{lock}:/run/gateway-lock",
        ]
        env = {
            **self.env,
            "PATH": "/fixture:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "STATE": "/fixture",
            "GATEWAY_SLOT_COUNT": "1",
            "GATEWAY_CONTROL_DIR": "/control",
            "GATEWAY_MANAGER_STATE_DIR": "/run/gateway-lock/on-demand",
        }
        for key in (
            "PATH",
            "STATE",
            "GATEWAY_DEPLOYMENT_ID",
            "GATEWAY_PLAY_HOST",
            "BYOND_SERVER",
            "GATEWAY_IMAGE_POLICY",
            "GATEWAY_PLAYER_IMAGE",
            "GATEWAY_CLIENT_AUTH",
            "GATEWAY_SELKIES_MASTER_SECRET",
            "GATEWAY_SLOT_COUNT",
            "GATEWAY_PAUSE_IDLE_SECONDS",
            "GATEWAY_CONTROL_DIR",
            "GATEWAY_MANAGER_STATE_DIR",
        ):
            command += ["-e", f"{key}={env[key]}"]
        subprocess.run(command + [image], check=True, capture_output=True, text=True)

        def cleanup_volumes():
            subprocess.run(
                ["docker", "stop", "-t", "1", name], capture_output=True, check=False
            )
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--cap-drop",
                    "ALL",
                    "-v",
                    f"{fixture}:/fixture",
                    "-v",
                    f"{control}:/control",
                    "-v",
                    f"{lock}:/lock",
                    "--entrypoint",
                    "sh",
                    image,
                    "-c",
                    "rm -rf /fixture/* /control/* /lock/*",
                ],
                capture_output=True,
                check=False,
            )

        self.addCleanup(cleanup_volumes)

        def wait_for(predicate):
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if predicate():
                    return
                time.sleep(0.1)
            logs = subprocess.run(
                ["docker", "logs", name], capture_output=True, text=True
            )
            self.fail(f"handoff timed out: {logs.stdout}\n{logs.stderr}")

        state = control / "state" / "LGplayer01"
        wait_for(lambda: state.exists() and state.read_text().startswith("running"))
        caps = subprocess.check_output(
            [
                "docker",
                "exec",
                name,
                "sh",
                "-c",
                "id -u; grep CapEff /proc/self/status",
            ],
            text=True,
        )
        self.assertIn("0\nCapEff:\t0000000000000000", caps)
        subprocess.run(
            [
                "docker",
                "exec",
                name,
                "/fixture/docker",
                "pause",
                "gatewaytest-player01",
            ],
            check=True,
        )
        wait_for(lambda: state.read_text().startswith("paused"))
        helper = subprocess.Popen(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--user",
                "65534:65534",
                "--tmpfs",
                "/tmp:rw,mode=1777",
                "-v",
                f"{control}:/control",
                "-v",
                f"{exchange}:/exchange",
                "-v",
                f"{binary}:/auth.test:ro",
                "-e",
                "GATEWAY_HANDOFF_HELPER=1",
                "--entrypoint",
                "/auth.test",
                image,
                "-test.run=^TestSharedVolumeHandoffHelper$",
                "-test.v",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.addCleanup(lambda: helper.poll() is None and helper.kill())
        wait_for(lambda: (exchange / "observed").exists() or helper.poll() is not None)
        self.assertTrue(
            (exchange / "observed").exists(),
            helper.communicate()[0] if helper.poll() is not None else "",
        )
        self.assertEqual(len((exchange / "observed").read_text()), 32)
        health.write_text("ok")
        output, _ = helper.communicate(timeout=45)
        self.assertEqual(helper.returncode, 0, output)


if __name__ == "__main__":
    unittest.main()
