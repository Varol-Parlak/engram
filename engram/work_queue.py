"""Durable contextual-indexing work queue, separate from the rebuildable vector queue."""

from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from time import time
from uuid import uuid4


POLICY_VERSION = 1
CONTEXT = "contextualize"
QUEUE_SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_rescans (
 id TEXT PRIMARY KEY, state TEXT NOT NULL CHECK(state IN ('active','paused','cancelled','complete')),
 created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ai_jobs (
 revision_id TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
 operation TEXT NOT NULL, policy INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('pending','running','complete','failed','cancelled')),
 attempts INTEGER NOT NULL DEFAULT 0,
 ready REAL NOT NULL DEFAULT 0,
 reason TEXT NOT NULL DEFAULT '', token TEXT NOT NULL DEFAULT '',
 manual INTEGER NOT NULL DEFAULT 0,
 rescan_id TEXT REFERENCES ai_rescans(id),
 PRIMARY KEY (revision_id, operation, policy));
CREATE INDEX IF NOT EXISTS ai_jobs_ready ON ai_jobs(operation,policy,state,manual,ready);
CREATE INDEX IF NOT EXISTS ai_jobs_rescan ON ai_jobs(rescan_id,state);
"""
QUEUE_TABLES = {
    "ai_rescans": ("id", "state", "created"),
    "ai_jobs": ("revision_id", "operation", "policy", "state", "attempts", "ready", "reason",
                "token", "manual", "rescan_id"),
}


def migrate_pending(_db):
    """Kept for v1/v2 backup restore compatibility; classification jobs are retired."""
    return None


@dataclass(frozen=True)
class Claim:
    revision_id: str
    token: str
    attempts: int
    manual: bool
    rescan_id: str | None
    operation: str


class StaleClaim(ValueError):
    """The work was replaced, paused or cancelled while its request was running."""


class WorkQueue:
    def __init__(self, store):
        self.store = store

    @property
    def db(self):
        return self.store.db

    def recover(self):
        with self.db:
            self.db.execute("""UPDATE ai_jobs SET state='pending',token='' WHERE state='running'
                               AND operation=? AND policy=?""", (CONTEXT, POLICY_VERSION))

    def enroll_contexts(self, before=None, limit=64):
        """Walk latest chat revisions in restartable, newest-first pages."""
        from . import contextual
        from .store import digest
        from .vectors import VectorIndex

        rows = self.db.execute("""SELECT r.rowid,r.id FROM revisions r
            WHERE r.rowid<? AND r.speaker IN ('user','assistant') AND r.origin GLOB '*://conversation/*'
            AND r.rowid=(SELECT max(rowid) FROM revisions WHERE source_id=r.source_id)
            ORDER BY r.rowid DESC LIMIT ?""", (before or 2**63 - 1, limit)).fetchall()
        sidecar = self.store.path.parent / "vectors.sqlite3"
        present = set()
        if sidecar.exists():
            with closing(VectorIndex(sidecar, readonly=True)) as index:
                present = {rid for _, rid in rows if index.db.execute(
                    "SELECT 1 FROM contexts WHERE target=?", (rid,)).fetchone()}
        with self.db:
            for _, rid in rows:
                self.db.execute("""DELETE FROM ai_jobs WHERE operation=? AND revision_id IN (
                    SELECT id FROM revisions WHERE source_id=(SELECT source_id FROM revisions WHERE id=?) AND id<>?)
                    """, (CONTEXT, rid, rid))
                inputs = contextual.inputs(self.store, rid)
                if not inputs:
                    self.db.execute("DELETE FROM ai_jobs WHERE revision_id=? AND operation=?", (rid, CONTEXT))
                    continue
                fingerprint = digest(contextual.provenance(inputs))
                old = self.db.execute("""SELECT state,reason FROM ai_jobs
                    WHERE revision_id=? AND operation=? AND policy=?""", (rid, CONTEXT, POLICY_VERSION)).fetchone()
                if old:
                    if old[0] == "running":
                        continue
                    if old[0] == "complete" and (rid in present or old[1] == fingerprint):
                        continue
                    if old[0] != "complete" and rid not in present:
                        continue
                self.db.execute("""INSERT OR REPLACE INTO ai_jobs(revision_id,operation,policy,state)
                    VALUES (?,?,?,?)""", (rid, CONTEXT, POLICY_VERSION, "complete" if rid in present else "pending"))
        return rows[-1][0] if len(rows) == limit else 0

    def context_totals(self):
        return Counter(dict(self.db.execute("""SELECT state,COUNT(*) FROM ai_jobs
            WHERE operation=? AND policy=? GROUP BY state""", (CONTEXT, POLICY_VERSION))))

    def claim_context(self):
        token = uuid4().hex
        with self.db:
            row = self.db.execute("""UPDATE ai_jobs SET state='running',token=?
                WHERE rowid=(SELECT j.rowid FROM ai_jobs j JOIN revisions r ON r.id=j.revision_id
                WHERE j.operation=? AND j.policy=? AND j.state='pending' AND j.ready<=?
                ORDER BY r.rowid DESC LIMIT 1) RETURNING revision_id,attempts""",
                (token, CONTEXT, POLICY_VERSION, time())).fetchone()
        return Claim(row[0], token, row[1], False, None, CONTEXT) if row else None

    def is_current(self, claim):
        return bool(self.db.execute("""SELECT 1 FROM ai_jobs WHERE revision_id=? AND operation=?
                                    AND policy=? AND state='running' AND token=?""",
                                    (claim.revision_id, claim.operation, POLICY_VERSION, claim.token)).fetchone())

    def _change(self, db, claim, state, reason="", delay=0, attempts=None):
        updated = db.execute("""UPDATE ai_jobs SET state=?, reason=?, ready=?, token='', attempts=?
                       WHERE revision_id=? AND operation=? AND policy=? AND state='running' AND token=?""",
                       (state, reason, time() + delay, claim.attempts if attempts is None else attempts,
                        claim.revision_id, claim.operation, POLICY_VERSION, claim.token))
        if not updated.rowcount:
            raise StaleClaim("Context work changed")

    def complete(self, db, claim, reason=""):
        self._change(db, claim, "complete", reason)

    def defer(self, claim, reason="", delay=0, *, temporary_failure=False):
        """Limit per-input retries. A missing backend is a queue-wide outage, so waits do not exhaust jobs."""
        with self.db:
            attempts = claim.attempts + int(temporary_failure)
            state = "failed" if attempts >= 3 else "pending"
            self._change(self.db, claim, state, reason, delay, attempts)

    def fail(self, claim, reason):
        with self.db:
            self._change(self.db, claim, "failed", reason, attempts=claim.attempts + 1)

    def retry(self, revision_id=None, operation=None):
        with self.db:
            cursor = self.db.execute("""UPDATE ai_jobs SET state='pending',ready=0,attempts=0,reason='',token=''
               WHERE operation=? AND policy=? AND (state='failed' OR (state='pending' AND reason<>''))
               AND (? IS NULL OR revision_id=?) AND (? IS NULL OR operation=?)""",
                (CONTEXT, POLICY_VERSION, revision_id, revision_id, operation, operation))
        return cursor.rowcount

    def failures(self, limit=100):
        return self.db.execute("""SELECT j.revision_id,s.path,j.reason,j.operation FROM ai_jobs j
            JOIN revisions r ON r.id=j.revision_id JOIN sources s ON s.id=r.source_id
            WHERE j.operation=? AND j.policy=? AND j.state='failed'
            ORDER BY r.rowid LIMIT ?""", (CONTEXT, POLICY_VERSION, limit)).fetchall()
