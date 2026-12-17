"""Loopback-only staging transport for opaque checkpoint references, with lease fencing."""
import hashlib
import hmac
import json
import math
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOOPBACK = "127.0.0.1"
MAX_BODY = 8192
MIN_TTL_S, MAX_TTL_S, MAX_CREDENTIAL_S = 1, 60, 900
MAX_FENCE = (1 << 63) - 1
SUBJECT = re.compile(r"[a-z][a-z0-9-]{0,63}")
SCOPE = re.compile(r"staging/[a-z0-9][a-z0-9._/-]{0,95}")
SHASUM = re.compile(r"[a-f0-9]{64}")
AUTHORIZATION = re.compile(r"Bearer ([A-Za-z0-9_-]{43})")
FIELDS = {
    "seed": {"scope", "checkpoint"},
    "status": {"scope"},
    "claim": {"scope", "ttl"},
    "heartbeat": {"scope", "token", "ttl"},
    "sweep": {"scope"},
    "write": {"scope", "token", "value"},
    "rollback": {"scope", "token"},
    "commit": {"scope", "token"},
}


def digest(raw):
    return hashlib.sha256(raw).digest()


class Rejected(Exception):
    def __init__(self, status, reason):
        self.status = status
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class Grant:
    """The operator supplies these values; no client may choose its subject."""

    subject: str
    token_digest: bytes
    not_before: float
    expires_at: float
    permissions: frozenset[tuple[str, str]]

    def __post_init__(self):
        if not SUBJECT.fullmatch(self.subject) or len(self.token_digest) != 32:
            raise ValueError("invalid identity")
        lifetime = self.expires_at - self.not_before
        if not math.isfinite(lifetime) or not 0 < lifetime <= MAX_CREDENTIAL_S:
            raise ValueError("invalid credential lifetime")
        if not isinstance(self.permissions, frozenset) or not self.permissions:
            raise ValueError("exact per-scope grants required")
        for scope, operation in self.permissions:
            if not SCOPE.fullmatch(scope) or operation not in FIELDS:
                raise ValueError("invalid scope or operation grant")


def validate(operation, body):
    if type(body) is not dict or set(body) != FIELDS[operation]:
        raise Rejected(400, "invalid_request")
    for key, value in body.items():
        pattern = {"scope": SCOPE, "value": SHASUM, "checkpoint": SHASUM}.get(key)
        if pattern and (not isinstance(value, str) or not pattern.fullmatch(value)):
            raise Rejected(400, "invalid_request")
        if key == "token" and (type(value) is not int or not 1 <= value <= MAX_FENCE):
            raise Rejected(400, "invalid_request")
        if key == "ttl" and (
            type(value) not in (int, float) or not MIN_TTL_S <= value <= MAX_TTL_S
        ):
            raise Rejected(400, "invalid_request")


class Ledger:
    def __init__(self, path, clock):
        self.path = path
        self.clock = clock
        with closing(self.connect()) as conn:
            if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise ValueError("persistent, single-host SQLite WAL storage required")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS staged_scopes (
                    scope TEXT PRIMARY KEY, subject TEXT, fence INTEGER NOT NULL,
                    lease_until REAL NOT NULL, checkpoint_sha TEXT NOT NULL,
                    working_sha TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS staged_events (
                    id INTEGER PRIMARY KEY, scope TEXT NOT NULL, action TEXT NOT NULL,
                    subject TEXT NOT NULL, fence INTEGER NOT NULL, ts REAL NOT NULL,
                    checkpoint_sha TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS staged_clock (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1), wall_time REAL NOT NULL
                );
                INSERT OR IGNORE INTO staged_clock VALUES(1, 0);
            """)

    def connect(self):
        conn = sqlite3.connect(self.path, timeout=3, isolation_level=None)
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    @contextmanager
    def transaction(self):
        with closing(self.connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except Rejected:
                # Only the clock watermark may have changed before validation rejects.
                conn.commit()
                raise
            except BaseException:
                conn.rollback()
                raise
            else:
                conn.commit()

    @staticmethod
    def scope_row(conn, scope):
        return conn.execute(
            "SELECT subject, fence, lease_until, checkpoint_sha, working_sha "
            "FROM staged_scopes WHERE scope=?", (scope,),
        ).fetchone()

    def action(self, grant, operation, body):
        with self.transaction() as conn:
            now = self.clock()
            last = conn.execute("SELECT wall_time FROM staged_clock").fetchone()[0]
            if not math.isfinite(now) or now < last:
                raise Rejected(503, "clock_unavailable")
            if not grant.not_before <= now < grant.expires_at:
                raise Rejected(401, "unauthenticated")
            conn.execute("UPDATE staged_clock SET wall_time=? WHERE singleton=1", (now,))

            scope = body["scope"]
            row = self.scope_row(conn, scope)
            if operation == "seed":
                if row:
                    raise Rejected(409, "exists")
                checkpoint = body["checkpoint"]
                conn.execute(
                    "INSERT INTO staged_scopes VALUES(?, NULL, 0, 0, ?, ?)",
                    (scope, checkpoint, checkpoint),
                )
            elif not row:
                raise Rejected(409, "missing")
            else:
                holder, fence, until, checkpoint, working = row
                if operation == "status":
                    pass
                elif operation == "claim":
                    if holder and now < until:
                        raise Rejected(409, "busy")
                    if fence == MAX_FENCE:
                        raise Rejected(409, "fence_exhausted")
                    conn.execute(
                        "UPDATE staged_scopes SET subject=?, fence=?, lease_until=?, "
                        "working_sha=checkpoint_sha WHERE scope=?",
                        (grant.subject, fence + 1, min(now + body["ttl"], grant.expires_at), scope),
                    )
                elif operation == "sweep":
                    if not holder or now < until:
                        raise Rejected(409, "not_expired")
                    conn.execute(
                        "UPDATE staged_scopes SET subject=NULL, lease_until=0, "
                        "working_sha=checkpoint_sha WHERE scope=?", (scope,),
                    )
                else:
                    if holder != grant.subject or fence != body["token"] or now >= until:
                        raise Rejected(409, "stale_or_unowned")
                    if operation == "heartbeat":
                        conn.execute(
                            "UPDATE staged_scopes SET lease_until=? WHERE scope=?",
                            (min(now + body["ttl"], grant.expires_at), scope),
                        )
                    elif operation == "write":
                        conn.execute(
                            "UPDATE staged_scopes SET working_sha=? WHERE scope=?",
                            (body["value"], scope),
                        )
                    elif operation == "commit":
                        conn.execute(
                            "UPDATE staged_scopes SET checkpoint_sha=working_sha, subject=NULL, "
                            "lease_until=0 WHERE scope=?", (scope,),
                        )
                    elif operation == "rollback":
                        conn.execute(
                            "UPDATE staged_scopes SET working_sha=checkpoint_sha, subject=NULL, "
                            "lease_until=0 WHERE scope=?", (scope,),
                        )

            # Get the accepted snapshot before releasing the database lock.
            holder, fence, until, checkpoint, working = self.scope_row(conn, scope)
            if operation != "status":
                conn.execute(
                    "INSERT INTO staged_events(scope,action,subject,fence,ts,checkpoint_sha) "
                    "VALUES(?,?,?,?,?,?)", (scope, operation, grant.subject, fence, now, checkpoint),
                )
            return {
                "ok": True,
                "scope": scope,
                "owner": holder,
                "token": fence,
                "lease_until": until,
                "lease_active": bool(holder and now < until),
                "checkpoint_sha": checkpoint,
                "working_sha": working,
            }


def unique_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


class Handler(BaseHTTPRequestHandler):
    server_version = "StagingClaims"
    sys_version = ""

    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, *args):
        # No request lines, credentials, principals or payloads in HTTP logs.
        pass

    def send_json(self, status, body):
        data = json.dumps(body, separators=(",", ":"), allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def authenticate(self):
        headers = self.headers.get_all("Authorization", [])
        match = AUTHORIZATION.fullmatch(headers[0]) if len(headers) == 1 else None
        if not match:
            raise Rejected(401, "unauthenticated")
        candidate = digest(match[1].encode("ascii"))
        grant = None
        for entry in self.server.grants:
            if hmac.compare_digest(candidate, entry.token_digest):
                grant = entry
        if grant is None or not grant.not_before <= self.server.clock() < grant.expires_at:
            raise Rejected(401, "unauthenticated")
        return grant

    def do_POST(self):
        try:
            if self.headers.get_all("Host", []) != [f"{LOOPBACK}:{self.server.server_port}"]:
                raise Rejected(400, "loopback_host_required")
            grant = self.authenticate()
            op = self.path[1:]
            if not self.path.startswith("/") or op not in FIELDS:
                raise Rejected(404, "unknown_operation")
            lengths = self.headers.get_all("Content-Length", [])
            if (
                self.headers.get_all("Content-Type", []) != ["application/json"]
                or self.headers.get_all("Transfer-Encoding")
                or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,9}", lengths[0])
            ):
                raise Rejected(400, "invalid_request")
            length = int(lengths[0])
            if length > MAX_BODY:
                raise Rejected(413, "request_too_large")
            body = json.loads(self.rfile.read(length), object_pairs_hook=unique_json)
            validate(op, body)
            if (body["scope"], op) not in grant.permissions:
                raise Rejected(403, "forbidden")
            self.send_json(200, self.server.ledger.action(grant, op, body))
        except Rejected as exc:
            self.send_json(exc.status, {"ok": False, "reason": exc.reason})
        except (ValueError, RecursionError, TimeoutError):
            self.send_json(400, {"ok": False, "reason": "invalid_request"})
        except sqlite3.Error:
            self.send_json(503, {"ok": False, "reason": "storage_unavailable"})


class StageHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # Keep handler tracebacks containing client details out of shared logs.
        pass


def serve(path, grants, *, enabled=False, clock=time.time):
    """Construct a sandbox listener explicitly; importing this module starts nothing."""
    if enabled is not True:
        raise ValueError("staging claims disabled")
    grants = tuple(grants)
    subjects = {g.subject for g in grants}
    digests = {g.token_digest for g in grants}
    if not grants or len(subjects) != len(grants) or len(digests) != len(grants):
        raise ValueError("distinct credentials and subjects required")
    ledger = Ledger(path, clock)
    server = StageHTTPServer((LOOPBACK, 0), Handler)
    server.grants = grants
    server.clock = clock
    server.ledger = ledger
    return server
