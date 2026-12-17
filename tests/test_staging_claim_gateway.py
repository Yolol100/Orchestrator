import hashlib
import http.client
import json
import multiprocessing
import secrets
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path

from scripts.staging_claim_gateway import Grant, LOOPBACK, MAX_BODY, digest, serve

SCOPE = "staging/claim-test"
ORIGINAL = hashlib.sha256(b"synthetic original checkpoint").hexdigest()
CHANGED = hashlib.sha256(b"synthetic next checkpoint").hexdigest()
WORKER_OPS = {"claim", "heartbeat", "write", "commit", "rollback", "status"}


def request(port, token, op, body=None, *, headers=None, raw=None):
    connection = http.client.HTTPConnection(LOOPBACK, port, timeout=5)
    data = json.dumps(body).encode() if raw is None else raw
    try:
        connection.request(
            "POST", f"/{op}", data,
            {"Authorization": "Bearer " + token, "Content-Type": "application/json",
             **(headers or {})},
        )
        res = connection.getresponse()
        return res.status, json.loads(res.read())
    finally:
        connection.close()


def competing_client(port, token, ready, output):
    ready.wait(timeout=12)
    result = request(port, token, "claim", {"scope": SCOPE, "ttl": 4})
    output.put(result)


class StagingClaimGatewayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name, "isolated.sqlite")
        self.now = 1000.0
        self.tokens = {n: secrets.token_urlsafe(32) for n in ("operator", "client-a", "client-b")}
        self.grants = list((
            self.grant("operator", {"seed", "sweep", "status"}),
            self.grant("client-a", WORKER_OPS),
            self.grant("client-b", WORKER_OPS),
        ))
        self.start_server()
        self.addCleanup(self.stop_server)
        reply = self.call("operator", "seed", checkpoint=ORIGINAL)
        self.assertEqual(reply["checkpoint_sha"], ORIGINAL)

    def grant(self, identity, operations, *, expires_at=1100):
        return Grant(
            identity, digest(self.tokens[identity].encode()),
            995.0, expires_at, frozenset((SCOPE, op) for op in operations),
        )

    def start_server(self):
        self.server = serve(self.db, self.grants, enabled=True, clock=lambda: self.now)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.thread.start()

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())

    def raw(self, identity, operation, **body):
        return request(self.server.server_port, self.tokens[identity], operation, {"scope": SCOPE, **body})

    def call(self, identity, operation, expected=200, **body):
        status, result = self.raw(identity, operation, **body)
        self.assertEqual(status, expected, result)
        return result

    def test_disabled_default_touches_no_storage_and_never_binds_publicly(self):
        ignored_db = Path(self.temp.name, "disabled.sqlite")
        with self.assertRaisesRegex(ValueError, "disabled"):
            serve(ignored_db, self.grants)
        self.assertFalse(ignored_db.exists())
        self.assertEqual(self.server.server_address[0], LOOPBACK)

    def test_two_independent_processes_and_distinct_credentials_choose_one_writer(self):
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(3)
        results = ctx.Queue()
        processes = [
            ctx.Process(
                target=competing_client,
                args=(self.server.server_port, self.tokens[client], barrier, results),
            )
            for client in ("client-a", "client-b")
        ]
        try:
            for process in processes:
                process.start()
            barrier.wait(timeout=12)
            replies = [results.get(timeout=12) for _ in processes]
            self.assertEqual(sorted(code for code, _ in replies), [200, 409])
            winner = next(val for code, val in replies if code == 200)
            loser = "client-a" if winner["owner"] == "client-b" else "client-b"
            self.assertEqual(
                self.call(loser, "write", 409, token=winner["token"], value=CHANGED)["reason"],
                "stale_or_unowned",
            )
            self.assertEqual(self.call("operator", "status")["working_sha"], ORIGINAL)
            for process in processes:
                process.join(timeout=5)
                self.assertEqual(process.exitcode, 0)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=5)
            results.close()
            results.join_thread()

    def test_server_identity_field_cannot_be_spoofed_and_wrong_scope_is_hidden(self):
        fence = self.call("client-a", "claim", ttl=2)["token"]
        spoof = self.call("client-b", "write", 400, owner="client-a", token=fence, value=CHANGED)
        self.assertEqual(spoof["reason"], "invalid_request")
        self.assertEqual(self.call("client-b", "claim", 403, scope="staging/other-scope", ttl=2)["reason"],
                         "forbidden")
        self.assertEqual(self.call("client-a", "seed", 403, checkpoint=CHANGED)["reason"], "forbidden")
        self.assertEqual(self.call("operator", "status")["working_sha"], ORIGINAL)

    def test_unknown_expired_and_duplicate_credentials_fail_closed(self):
        port = self.server.server_port
        status, _ = request(port, secrets.token_urlsafe(32), "status", {"scope": SCOPE})
        self.assertEqual(status, 401)
        with self.assertRaisesRegex(ValueError, "distinct"):
            serve(self.db, [self.grants[0], self.grants[0]], enabled=True)
        self.now = 1100.0
        self.call("client-a", "status", 401)

    def test_heartbeat_expiry_and_stale_fence_all_mutations(self):
        first = self.call("client-a", "claim", ttl=2)
        self.now += 1.0
        renewed = self.call("client-a", "heartbeat", token=first["token"], ttl=4)
        self.assertGreater(renewed["lease_until"], first["lease_until"])
        self.now += 2.1
        self.call("client-b", "claim", 409, ttl=2)
        self.call("client-a", "write", token=first["token"], value=CHANGED)
        self.now = renewed["lease_until"]
        self.call("client-a", "commit", 409, token=first["token"])
        swept = self.call("operator", "sweep")
        self.assertEqual(swept["working_sha"], ORIGINAL)
        second = self.call("client-b", "claim", ttl=4)
        self.assertEqual(second["token"], first["token"] + 1)
        for op, extra in (("write", {"value": CHANGED}), ("heartbeat", {"ttl": 2}),
                          ("commit", {}), ("rollback", {})):
            self.call("client-a", op, 409, token=first["token"], **extra)
        self.assertEqual(self.call("operator", "status")["checkpoint_sha"], ORIGINAL)

    def test_lifetime_is_bounded_by_credential_expiry(self):
        self.stop_server()
        self.grants[1] = self.grant("client-a", WORKER_OPS, expires_at=1002.0)
        self.start_server()
        lease = self.call("client-a", "claim", ttl=60)
        self.assertEqual(lease["lease_until"], 1002.0)
        self.now = 1002.0
        self.call("client-a", "status", 401)
        self.assertEqual(self.call("client-b", "claim", ttl=4)["token"], lease["token"] + 1)

    def test_restart_preserves_active_fence_and_exact_commit_readback(self):
        lease = self.call("client-a", "claim", ttl=4)
        self.call("client-a", "write", token=lease["token"], value=CHANGED)
        self.stop_server()
        self.start_server()
        reopened = self.call("operator", "status")
        self.assertTrue(reopened["lease_active"])
        self.assertEqual((reopened["owner"], reopened["token"]), ("client-a", lease["token"]))
        self.assertEqual((reopened["checkpoint_sha"], reopened["working_sha"]), (ORIGINAL, CHANGED))
        self.call("client-b", "claim", 409, ttl=4)
        self.call("client-a", "commit", token=lease["token"])
        self.stop_server()
        self.start_server()
        current = self.call("operator", "status")
        self.assertEqual((current["owner"], current["checkpoint_sha"]), (None, CHANGED))
        self.assertEqual(self.call("client-b", "claim", ttl=4)["token"], lease["token"] + 1)
        with closing(sqlite3.connect(self.db)) as conn:
            audit = conn.execute(
                "SELECT subject, fence, checkpoint_sha FROM staged_events WHERE action='commit'",
            ).fetchone()
        self.assertEqual(audit, ("client-a", lease["token"], CHANGED))

    def test_rollback_recovers_checkpoint_but_previous_fence_cannot_return(self):
        lease = self.call("client-a", "claim", ttl=4)
        self.call("client-a", "write", token=lease["token"], value=CHANGED)
        result = self.call("client-a", "rollback", token=lease["token"])
        self.assertEqual(result["working_sha"], result["checkpoint_sha"])
        self.assertEqual(result["checkpoint_sha"], ORIGINAL)
        self.assertFalse(result["lease_active"])
        new = self.call("client-a", "claim", ttl=4)
        self.assertGreater(new["token"], lease["token"])
        self.call("client-a", "commit", 409, token=lease["token"])

    def test_persisted_clock_watermark_blocks_clock_regression(self):
        first = self.call("client-a", "claim", ttl=2)
        self.now = first["lease_until"]
        self.call("client-a", "commit", 409, token=first["token"])
        self.stop_server()
        self.now -= 1
        self.start_server()
        self.assertEqual(self.call("client-a", "commit", 503, token=first["token"])["reason"],
                         "clock_unavailable")
        self.now = first["lease_until"]
        second = self.call("client-b", "claim", ttl=4)
        self.assertEqual(second["token"], first["token"] + 1)

    def test_invalid_body_duplicate_fields_host_and_size_fail_without_claiming(self):
        for data in (b"false", b"null", b"{", b'{"scope":"staging/claim-test","ttl":3,"ttl":5}'):
            status, _ = request(self.server.server_port, self.tokens["client-a"], "claim", raw=data)
            self.assertEqual(status, 400)
        port, token = self.server.server_port, self.tokens["client-a"]
        self.assertEqual(request(port, token, "claim", raw=b" " * (MAX_BODY + 1))[0], 413)
        self.assertEqual(request(port, token, "claim", {"scope": SCOPE, "ttl": 2},
                                 headers={"Host": "external.invalid"})[0], 400)
        self.call("client-a", "claim", 400, ttl=float("inf"))
        self.assertEqual(self.call("operator", "status")["token"], 0)


if __name__ == "__main__":
    unittest.main()
