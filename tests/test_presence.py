import importlib.util
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gateway_auth", ROOT / "auth/service.py")
auth = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(auth)


class FakeBoundary:
    def __init__(self):
        self.fail_generation = False
        self.fail_all = False
        self.fenced = []

    def fence_generation(self, slot, generation):
        if self.fail_generation:
            raise OSError("stream boundary unavailable")
        self.fenced.append((slot, generation))
        return True

    def fence_all(self, epoch):
        if self.fail_all:
            raise OSError("stream boundary unavailable")
        self.fenced.append(("all", epoch))
        return True


class ControllerPresenceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = auth.Store(str(Path(self.temp.name) / "auth.db"))
        self.client, key = self.store.issue()
        self.session = self.store.login(key)
        self.other, other_key = self.store.issue()
        self.other_session = self.store.login(other_key)
        self.slots = {"LGplayer01": "/LGplayer01/"}
        self.ownership = auth.Ownership(self.store, self.slots)
        self.ownership.fenced_restart(self.ownership.epoch)
        self.boundary = FakeBoundary()
        self.now = 0
        self.presence = auth.ControllerPresence(
            self.ownership, self.boundary, clock=lambda: self.now
        )

    def tearDown(self):
        self.temp.cleanup()

    def claim(self):
        result = self.ownership.join("LGplayer01", self.session, "play")
        self.presence.claim_started("LGplayer01")
        return self.ownership.lease("LGplayer01")[:2], result

    def connect(
        self, lease, connection_id, role="controller", confirmed=True, now=None
    ):
        self.presence.controller_connected(
            "LGplayer01", *lease, connection_id, role, confirmed, now=now
        )

    def test_initial_connect_grace_releases_only_after_fencing(self):
        lease, _ = self.claim()
        self.presence.sweep(now=29)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "yours")
        self.presence.sweep(now=30)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "free")
        self.assertEqual(self.boundary.fenced, [("LGplayer01", lease[1])])

    def test_reconnect_within_grace_and_multiple_controller_connections(self):
        lease, _ = self.claim()
        self.connect(lease, "tab-one", now=1)
        self.connect(lease, "tab-two", now=2)
        self.presence.disconnected("LGplayer01", *lease, "tab-one", "controller", now=3)
        self.presence.sweep(now=32)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "yours")
        self.connect(lease, "tab-three", now=32)
        self.presence.disconnected(
            "LGplayer01", *lease, "tab-two", "controller", now=33
        )
        self.presence.disconnected(
            "LGplayer01", *lease, "tab-three", "controller", now=34
        )
        self.presence.sweep(now=63)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "yours")
        self.presence.sweep(now=64)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "free")

    def test_viewer_presence_and_disconnect_do_not_affect_controller_lease(self):
        lease, _ = self.claim()
        self.ownership.join("LGplayer01", self.other_session, "watch")
        self.connect(lease, "controller", now=1)
        with self.assertRaises(PermissionError):
            self.connect(lease, "viewer", role="viewer", now=1)
        self.assertFalse(
            self.presence.disconnected("LGplayer01", *lease, "viewer", "viewer", now=2)
        )
        self.presence.heartbeat("LGplayer01", *lease, "controller", now=14)
        self.presence.sweep(now=20)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "yours")
        self.presence.disconnected(
            "LGplayer01", *lease, "controller", "controller", now=21
        )
        self.presence.sweep(now=50)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "yours")
        self.presence.sweep(now=51)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "free")

    def test_abrupt_loss_uses_liveness_timeout_then_reconnect_grace(self):
        lease, _ = self.claim()
        self.connect(lease, "unstable", now=1)
        self.presence.sweep(now=15)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "yours")
        self.presence.sweep(now=44)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "yours")
        self.presence.sweep(now=46)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "free")

    def test_duplicate_disconnect_cannot_extend_grace_or_revive_lease(self):
        lease, _ = self.claim()
        self.connect(lease, "once", now=1)
        self.assertTrue(
            self.presence.disconnected(
                "LGplayer01", *lease, "once", "controller", now=2
            )
        )
        self.assertFalse(
            self.presence.disconnected(
                "LGplayer01", *lease, "once", "controller", now=20
            )
        )
        with self.assertRaises(auth.OwnershipConflict):
            self.connect(lease, "too-late", now=32)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "free")

    def test_heartbeat_and_second_connection_keep_lease_live(self):
        lease, _ = self.claim()
        self.connect(lease, "one", now=0)
        self.connect(lease, "two", now=0)
        self.presence.heartbeat("LGplayer01", *lease, "one", now=14)
        self.presence.sweep(now=15)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "yours")
        self.presence.heartbeat("LGplayer01", *lease, "one", now=28)
        self.presence.sweep(now=29)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "yours")

    def test_boundary_failure_quarantines_until_retry_succeeds(self):
        lease, _ = self.claim()
        self.boundary.fail_generation = True
        self.presence.sweep(now=30)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "unknown")
        with self.assertRaises(auth.OwnershipUnavailable):
            self.ownership.join("LGplayer01", self.other_session, "play")
        self.boundary.fail_generation = False
        self.presence.sweep(now=31)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "free")
        self.assertEqual(self.boundary.fenced[-1], ("LGplayer01", lease[1]))
        self.assertEqual(
            self.ownership.join("LGplayer01", self.other_session, "play")["role"],
            "controller",
        )

    def test_voluntary_release_requires_confirmed_revocation(self):
        lease, _ = self.claim()
        self.connect(lease, "controller", now=1)
        self.boundary.fail_generation = True
        self.assertFalse(self.presence.release("LGplayer01", self.session))
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "unknown")
        with self.assertRaises(auth.OwnershipUnavailable):
            self.ownership.join("LGplayer01", self.other_session, "play")
        self.boundary.fail_generation = False
        self.presence.sweep(now=2)
        self.assertEqual(self.ownership.view(self.session)["LGplayer01"], "free")

    def test_restart_stays_quarantined_until_boundary_fencing_confirms(self):
        self.ownership.join("LGplayer01", self.session, "play")
        restarted = auth.Ownership(self.store, self.slots)
        recovery_boundary = FakeBoundary()
        recovery = auth.ControllerPresence(restarted, recovery_boundary)
        recovery_boundary.fail_all = True
        self.assertFalse(recovery.recover())
        with self.assertRaises(auth.OwnershipUnavailable):
            restarted.join("LGplayer01", self.other_session, "play")
        recovery_boundary.fail_all = False
        self.assertTrue(recovery.recover())
        self.assertEqual(
            restarted.join("LGplayer01", self.other_session, "play")["role"],
            "controller",
        )

    def test_unconfirmed_or_invalid_controller_connection_is_rejected(self):
        lease, _ = self.claim()
        with self.assertRaises(PermissionError):
            self.connect(lease, "not-confirmed", confirmed=False)
        with self.assertRaises(ValueError):
            self.connect(lease, "bad connection id")
        with self.assertRaises(auth.OwnershipConflict):
            self.connect(lease, "duplicate-generation", now=31)

    def test_stale_generation_cannot_heartbeat_after_release(self):
        lease, _ = self.claim()
        self.connect(lease, "old", now=1)
        self.presence.release("LGplayer01", self.session)
        with self.assertRaises(auth.OwnershipUnavailable):
            self.presence.heartbeat("LGplayer01", *lease, "old", now=2)


if __name__ == "__main__":
    unittest.main()
