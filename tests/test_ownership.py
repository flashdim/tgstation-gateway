import http.client
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gateway_auth", ROOT / "auth/service.py")
auth = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(auth)


class OwnershipTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = auth.Store(str(Path(self.temp.name) / "auth.db"))
        self.client, key = self.store.issue()
        self.session = self.store.login(key)
        self.second_session = self.store.login(key)
        self.other, other_key = self.store.issue()
        self.other_session = self.store.login(other_key)
        self.slots = {"LGplayer01": "/LGplayer01/", "LGplayer02": "/LGplayer02/"}
        self.authority = auth.Ownership(self.store, self.slots)

    def tearDown(self):
        self.temp.cleanup()

    def ready(self):
        self.authority.fenced_restart(self.authority.epoch)

    def test_simultaneous_claims_and_reconnect(self):
        self.ready()
        barrier = threading.Barrier(2)
        decisions = []

        def claim(session):
            barrier.wait()
            decisions.append(self.authority.join("LGplayer01", session, "play"))

        threads = [
            threading.Thread(target=claim, args=(session,))
            for session in (self.session, self.other_session)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertCountEqual([x["role"] for x in decisions], ["controller", "viewer"])
        owner = (
            self.session
            if self.authority.view(self.session)["LGplayer01"] == "yours"
            else self.other_session
        )
        self.assertEqual(
            self.authority.join("LGplayer01", owner, "play")["role"], "controller"
        )
        self.assertEqual(self.authority.view(owner)["LGplayer02"], "free")
        with self.assertRaises(auth.OwnershipConflict):
            self.authority.join("LGplayer02", owner, "play")

    def test_watch_and_owner_across_sessions(self):
        self.ready()
        with self.assertRaises(auth.OwnershipConflict):
            self.authority.join("LGplayer01", self.other_session, "watch")
        self.assertEqual(self.authority.view(self.session)["LGplayer01"], "free")
        self.assertEqual(
            self.authority.join("LGplayer01", self.session, "play")["role"],
            "controller",
        )
        self.assertEqual(
            self.authority.join("LGplayer01", self.second_session, "play")["role"],
            "controller",
        )
        self.assertEqual(
            self.authority.join("LGplayer01", self.other_session, "watch")["role"],
            "viewer",
        )
        self.assertEqual(
            self.authority.view(self.other_session)["LGplayer01"], "occupied"
        )
        self.assertEqual(
            self.authority.grant("LGplayer01", self.other_session)[2], "viewer"
        )
        self.assertEqual(
            self.authority.join("LGplayer02", self.other_session, "play")["role"],
            "controller",
        )

    def test_same_client_simultaneous_different_slot_claims(self):
        self.ready()
        barrier = threading.Barrier(2)
        results = []

        def claim(slot, session):
            barrier.wait()
            try:
                results.append(self.authority.join(slot, session, "play")["role"])
            except auth.OwnershipConflict:
                results.append("conflict")

        threads = [
            threading.Thread(target=claim, args=pair)
            for pair in (
                ("LGplayer01", self.session),
                ("LGplayer02", self.second_session),
            )
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertCountEqual(results, ["controller", "conflict"])

    def test_release_requires_fencing_and_invalidates_grants(self):
        self.ready()
        self.authority.join("LGplayer01", self.session, "play")
        self.authority.join("LGplayer01", self.other_session, "watch")
        with self.assertRaises(PermissionError):
            self.authority.release("LGplayer01", self.other_session)
        generation = self.authority.release("LGplayer01", self.second_session)
        self.assertEqual(self.authority.view(self.session)["LGplayer01"], "unknown")
        for session in (self.session, self.other_session):
            with self.assertRaises(PermissionError):
                self.authority.grant("LGplayer01", session)
            with self.assertRaises(auth.OwnershipUnavailable):
                self.authority.join("LGplayer01", session, "play")
        with self.assertRaises(auth.OwnershipConflict):
            self.authority.fenced_release("LGplayer01", auth.token(16))
        self.assertEqual(self.authority.pending_fences(), {"LGplayer01": generation})
        with self.assertRaises(auth.OwnershipUnavailable):
            self.authority.join("LGplayer02", self.session, "play")
        self.authority.fenced_release("LGplayer01", generation)
        self.assertEqual(
            self.authority.join("LGplayer01", self.other_session, "play")["role"],
            "controller",
        )
        with self.assertRaises(auth.OwnershipConflict):
            self.authority.fenced_release("LGplayer01", generation)
        with self.assertRaises(PermissionError):
            self.authority.grant("LGplayer01", self.session)

    def test_quarantined_owner_does_not_block_unrelated_client(self):
        self.ready()
        self.authority.join("LGplayer01", self.session, "play")
        self.authority.release("LGplayer01", self.session)

        self.assertEqual(
            self.authority.join("LGplayer02", self.other_session, "play")["role"],
            "controller",
        )

    def test_join_prunes_grants_for_logged_out_sessions(self):
        self.ready()
        self.authority.join("LGplayer01", self.session, "play")
        self.authority.join("LGplayer01", self.other_session, "watch")
        viewer_id = self.store.authenticate(self.other_session)[1]
        self.store.logout(self.other_session)

        self.authority.join("LGplayer01", self.second_session, "play")

        self.assertNotIn(("LGplayer01", viewer_id), self.authority.grants)

    def test_join_and_release_respect_deadlines(self):
        self.ready()
        self.authority.join("LGplayer01", self.session, "play")
        authenticate = self.store.authenticate

        def delayed_authentication(session):
            time.sleep(0.02)
            return authenticate(session)

        with mock.patch.object(
            self.store, "authenticate", side_effect=delayed_authentication
        ):
            with self.assertRaises(TimeoutError):
                self.authority.join(
                    "LGplayer02", self.other_session, "play", time.monotonic() + 0.01
                )
            with self.assertRaises(TimeoutError):
                self.authority.release(
                    "LGplayer01", self.session, time.monotonic() + 0.01
                )

        self.assertEqual(self.authority.records["LGplayer02"]["state"], "free")
        self.assertEqual(self.authority.records["LGplayer01"]["state"], "owned")

    def test_join_and_release_bound_lock_wait_by_deadline(self):
        self.ready()
        self.authority.join("LGplayer01", self.session, "play")

        self.authority.lock.acquire()
        try:
            with self.assertRaises(TimeoutError):
                self.authority.join(
                    "LGplayer02", self.other_session, "play", time.monotonic() + 0.01
                )
            with self.assertRaises(TimeoutError):
                self.authority.release(
                    "LGplayer01", self.session, time.monotonic() + 0.01
                )
        finally:
            self.authority.lock.release()

        self.assertEqual(self.authority.records["LGplayer02"]["state"], "free")
        self.assertEqual(self.authority.records["LGplayer01"]["state"], "owned")

    def test_restart_unknown_until_all_prior_streams_fenced(self):
        self.ready()
        self.authority.join("LGplayer01", self.session, "play")
        restarted = auth.Ownership(self.store, self.slots)
        self.assertNotEqual(restarted.epoch, self.authority.epoch)
        self.assertEqual(set(restarted.view(self.session).values()), {"unknown"})
        with self.assertRaises(auth.OwnershipUnavailable):
            restarted.join("LGplayer01", self.session, "play")
        with self.assertRaises(auth.OwnershipConflict):
            restarted.fenced_restart(self.authority.epoch)
        restarted.fenced_restart(restarted.epoch)
        self.assertEqual(
            restarted.join("LGplayer01", self.other_session, "play")["role"],
            "controller",
        )

    def test_revocation_and_stream_boundary_restart(self):
        self.ready()
        self.authority.join("LGplayer01", self.session, "play")
        self.authority.join("LGplayer01", self.other_session, "watch")
        epoch, generation, owner = self.authority.lease("LGplayer01")
        self.assertEqual(owner, self.client)
        self.store.change(self.client, False)
        with self.assertRaises(auth.Unauthenticated):
            self.authority.release("LGplayer01", self.session)
        with self.assertRaises(auth.OwnershipConflict):
            self.authority.quarantine("LGplayer01", epoch, auth.token(16))
        self.authority.quarantine("LGplayer01", epoch, generation)
        self.authority.fenced_release("LGplayer01", generation)
        self.authority.join("LGplayer01", self.other_session, "play")
        previous_epoch = self.authority.epoch
        previous_generation = self.authority.lease("LGplayer01")[1]
        epoch = self.authority.boundary_restart()
        self.assertNotEqual(epoch, previous_epoch)
        with self.assertRaises(PermissionError):
            self.authority.grant("LGplayer01", self.other_session)
        with self.assertRaises(auth.OwnershipConflict):
            self.authority.fenced_release("LGplayer01", previous_generation)
        with self.assertRaises(auth.OwnershipConflict):
            self.authority.fenced_restart(previous_epoch)
        with self.assertRaises(auth.OwnershipUnavailable):
            self.authority.join("LGplayer01", self.other_session, "play")
        self.authority.fenced_restart(epoch)
        self.assertEqual(
            self.authority.join("LGplayer01", self.other_session, "play")["role"],
            "controller",
        )

    def test_invalid_identity_slots_state_and_unavailable_store(self):
        self.ready()
        with self.assertRaises(auth.Unauthenticated):
            self.authority.join("LGplayer01", "invalid", "play")
        with self.assertRaises(KeyError):
            self.authority.join("LGplayer03", self.session, "play")
        with self.assertRaises(ValueError):
            self.authority.join("LGplayer01", self.session, "invalid")
        with mock.patch.object(
            self.store, "authenticate", return_value=("LGplayer01", "bad")
        ):
            with self.assertRaises(auth.OwnershipUnavailable):
                self.authority.join("LGplayer01", self.session, "play")
        with mock.patch.object(
            self.store, "authenticate", side_effect=auth.sqlite3.OperationalError
        ):
            with self.assertRaises(auth.OwnershipUnavailable):
                self.authority.join("LGplayer01", self.session, "play")
        self.authority.records["LGplayer02"] = {"state": "corrupt"}
        with self.assertRaises(auth.OwnershipUnavailable):
            self.authority.join("LGplayer01", self.session, "play")
        with self.assertRaises(auth.OwnershipUnavailable):
            self.authority.view(self.session)

    def test_config_rejects_unsafe_paths(self):
        for slots in ({}, {"a": "//evil/"}, {"a": "/../"}, {"a": "/x/", "b": "/x/"}):
            with self.subTest(slots=slots), self.assertRaises(ValueError):
                auth.Ownership(self.store, slots)

    def test_http_identity_csrf_read_and_release(self):
        self.ready()
        with auth.Server(
            ("127.0.0.1", 0),
            self.store,
            "https://gateway.example",
            ["127.0.0.1"],
            ownership=self.authority,
        ) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:

                def request(
                    method,
                    path,
                    session=None,
                    origin="https://gateway.example",
                    body=None,
                ):
                    conn = http.client.HTTPConnection(
                        "127.0.0.1", server.server_port, timeout=5
                    )
                    headers = {"X-Forwarded-Proto": "https", "Origin": origin}
                    if session:
                        headers["Cookie"] = f"{auth.COOKIE}={session}"
                    if body is not None:
                        headers["Content-Type"] = "application/json"
                        body = json.dumps(body)
                    conn.request(method, path, body=body, headers=headers)
                    response = conn.getresponse()
                    result = (
                        response.status,
                        dict(response.getheaders()),
                        response.read(),
                    )
                    conn.close()
                    return result

                path = "/slots/LGplayer01/join"
                self.assertEqual(request("POST", path, body={"intent": "play"})[0], 401)
                self.assertEqual(
                    request(
                        "POST",
                        path,
                        self.session,
                        "https://evil.example",
                        {"intent": "play"},
                    )[0],
                    403,
                )
                self.assertEqual(request("GET", path, self.session)[0], 404)
                status, headers, body = request(
                    "GET", "/_gateway/ownership", self.session
                )
                self.assertEqual(status, 200)
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertEqual(json.loads(body)["LGplayer01"], "free")
                self.assertEqual(
                    request(
                        "POST",
                        "/slots/missing/join",
                        self.session,
                        body={"intent": "play"},
                    )[0],
                    404,
                )
                status, _, body = request(
                    "POST", path, self.session, body={"intent": "play"}
                )
                self.assertEqual(status, 200)
                self.assertEqual(
                    json.loads(body),
                    {"role": "controller", "stream_path": "/LGplayer01/"},
                )
                self.assertEqual(
                    request(
                        "POST", "/slots/LGplayer01/release", self.other_session, body={}
                    )[0],
                    403,
                )
                self.assertEqual(
                    request("POST", "/slots/LGplayer01/release", self.session, body={})[
                        0
                    ],
                    503,
                )
                self.assertEqual(
                    json.loads(request("GET", "/_gateway/ownership", self.session)[2])[
                        "LGplayer01"
                    ],
                    "unknown",
                )
                self.assertEqual(
                    request("POST", path, self.other_session, body={"intent": "play"})[
                        0
                    ],
                    503,
                )
                server.ownership = None
                self.assertEqual(
                    request("POST", path, self.session, body={"intent": "play"})[0], 503
                )
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
