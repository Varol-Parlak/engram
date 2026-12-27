"""Durable classification work, separate from the rebuildable vector queue."""

from collections import Counter
from dataclasses import dataclass
from random import Random
from time import time
from uuid import uuid4


POLICY_VERSION = 1
OPERATION = "classify"
PREFERENCES = "preferences"
CONTEXT = "contextualize"
SPEAKERS = ("user", "assistant")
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


def enroll_capture(db, revision_id, speaker, *, assess_reference=False):
    if speaker in SPEAKERS or (speaker == "reference" and assess_reference):
        db.execute("""INSERT OR IGNORE INTO ai_jobs(revision_id,operation,policy,state)
                      VALUES (?,?,?,'pending')""", (revision_id, OPERATION, POLICY_VERSION))


def enroll_preference(db, revision_id):
    db.execute("""INSERT INTO ai_jobs(revision_id,operation,policy,state) VALUES (?,?,?,'pending')
                  ON CONFLICT (revision_id,operation,policy) DO UPDATE SET state='pending', ready=0,
                  attempts=0,reason='',token=''""", (revision_id, PREFERENCES, POLICY_VERSION))


def migrate_pending(db):
    """Preserve unfinished work from libraries that enabled background review."""
    import json

    hints = db.execute("SELECT value FROM settings WHERE key='hints'").fetchone()
    if not hints or not json.loads(hints[0]):
        return
    events = [(seq, json.loads(data)) for seq, data in db.execute("SELECT seq,data FROM events ORDER BY seq")]
    undone = {seq for _, data in events for seq in data.get("undo", [])}
    processed = {}
    for seq, data in events:
        if seq not in undone:
            processed.update(data.get("processed", {}))
    for rid, speaker in db.execute("SELECT id,speaker FROM revisions"):
        if not processed.get(rid):
            enroll_capture(db, rid, speaker)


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
                               AND operation IN (?,?,?) AND policy=?""", (OPERATION, PREFERENCES, CONTEXT, POLICY_VERSION))
            self._finish_rescans(self.db)

    def request(self, revision_id):
        with self.db:
            row = self.db.execute("SELECT speaker FROM revisions WHERE id=?", (revision_id,)).fetchone()
            if not row or row[0] not in SPEAKERS:
                return False
            self.db.execute("""INSERT INTO ai_jobs(revision_id,operation,policy,state,manual)
                               VALUES (?,?,?,'pending',1)
                               ON CONFLICT (revision_id,operation,policy) DO UPDATE SET ready=0,
                               attempts=0,reason='',state='pending',manual=1,token='',rescan_id=NULL""",
                            (revision_id, OPERATION, POLICY_VERSION))
            self._finish_rescans(self.db)
        return True

    def enroll_contexts(self, before=None, limit=64):
        """Walk latest chat revisions in restartable, newest-first pages."""
        from . import contextual
        from .store import digest
        from .vectors import VectorIndex
        from contextlib import closing

        rows = self.db.execute("""SELECT r.rowid,r.id FROM revisions r
            WHERE r.rowid<? AND r.speaker IN ('user','assistant') AND r.origin GLOB '*://conversation/*'
            AND r.rowid=(SELECT max(rowid) FROM revisions WHERE source_id=r.source_id)
            ORDER BY r.rowid DESC LIMIT ?""", (before or 2**63-1, limit)).fetchall()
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

    def claim(self, *, manual_only=False):
        token = uuid4().hex
        with self.db:
            row = self.db.execute("""UPDATE ai_jobs SET state='running', token=?
                WHERE rowid = (SELECT j.rowid FROM ai_jobs j JOIN revisions r ON r.id=j.revision_id
                WHERE j.operation IN (?,?) AND j.policy=? AND j.state='pending' AND j.ready<=?
                AND (j.manual=1 OR NOT ?)
                AND (j.rescan_id IS NULL OR EXISTS (SELECT 1 FROM ai_rescans s
                    WHERE s.id=j.rescan_id AND s.state='active'))
                ORDER BY j.manual DESC, j.rescan_id IS NOT NULL, r.rowid LIMIT 1)
                RETURNING revision_id, attempts, manual, rescan_id, operation""",
                (token, OPERATION, PREFERENCES, POLICY_VERSION, time(), manual_only)).fetchone()
        return Claim(row[0], token, row[1], bool(row[2]), row[3], row[4]) if row else None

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
            raise StaleClaim("Classification work changed")
        self._finish_rescans(db)

    def complete(self, db, claim):
        self._change(db, claim, "complete")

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
               WHERE operation IN (?,?,?) AND policy=? AND (state='failed' OR (state='pending' AND reason<>''))
               AND (rescan_id IS NULL OR EXISTS (SELECT 1 FROM ai_rescans s WHERE s.id=ai_jobs.rescan_id
                    AND s.state IN ('active','paused')))
               AND (? IS NULL OR revision_id=?) AND (? IS NULL OR operation=?)""",
                (OPERATION, PREFERENCES, CONTEXT, POLICY_VERSION, revision_id, revision_id, operation, operation))
        return cursor.rowcount

    def totals(self):
        return Counter(dict(self.db.execute("""SELECT state,COUNT(*) FROM ai_jobs
             WHERE operation IN (?,?) AND policy=? GROUP BY state""", (OPERATION, PREFERENCES, POLICY_VERSION))))

    def failures(self, limit=100):
        return self.db.execute("""SELECT j.revision_id,s.path,j.reason,j.operation FROM ai_jobs j
            JOIN revisions r ON r.id=j.revision_id JOIN sources s ON s.id=r.source_id
            WHERE j.operation IN (?,?,?) AND j.policy=? AND j.state='failed'
            ORDER BY r.rowid LIMIT ?""", (OPERATION, PREFERENCES, CONTEXT, POLICY_VERSION, limit)).fetchall()

    def historical(self, library, *, source="", project=None, since="", until=""):
        """Return revision IDs and a bounded local text sample for the preview."""
        project_ids = None
        if project:
            project_ids = {proof["revision_id"] for item in library.items.values()
                           if item["project_id"] == project for proof in item.get("evidence", [])}
            project_ids.update(rid for (rid,) in self.db.execute("""SELECT r.id FROM revisions r
                        JOIN sources s ON s.id=r.source_id WHERE s.root=?""", (f"project:{project}",)))
        rows = self.db.execute("""SELECT r.id,r.origin,s.path,s.root,r.speaker,j.state FROM revisions r
           JOIN sources s ON s.id=r.source_id LEFT JOIN ai_jobs j
           ON j.revision_id=r.id AND j.operation=? AND j.policy=?
           WHERE (?='' OR substr(r.written,1,10)>=?) AND (?='' OR substr(r.written,1,10)<=?)
           ORDER BY r.written,r.rowid""", (OPERATION, POLICY_VERSION, since, since, until, until)).fetchall()
        selected, samples, counts = [], [], Counter()
        sampler = Random(0)
        source = source.strip().casefold()
        index_only = self.store.get("index_chats_only", False)
        for rid, origin, path, root, speaker, state in rows:
            if (project_ids is not None and rid not in project_ids) or (source and not any(
                    source in value.casefold() for value in (origin, path, root))):
                continue
            counts["matched"] += 1
            if index_only and origin.startswith(("chatgpt://", "gemini://", "claude://", "messages://")):
                counts["excluded"] += 1
                continue
            if state and state != "cancelled":
                counts["existing"] += 1
                continue
            body = self.store.ai_body(rid) if speaker in SPEAKERS else ""
            if not body.strip():
                counts["excluded"] += 1
                continue
            selected.append(rid)
            if len(samples) < 20:
                samples.append(body)
            elif (index := sampler.randrange(len(selected))) < len(samples):
                samples[index] = body
        counts["eligible"] = len(selected)
        return selected, samples, counts

    def start_rescan(self, revision_ids):
        run = uuid4().hex
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.active_rescan():
                raise ValueError("Pause, resume or cancel the existing historical pass first.")
            self.db.execute("INSERT INTO ai_rescans VALUES (?,'active',?)", (run, time()))
            self.db.executemany("""INSERT INTO ai_jobs(revision_id,operation,policy,state,rescan_id)
                    VALUES (?,?,?,'pending',?) ON CONFLICT (revision_id,operation,policy) DO UPDATE SET
                    state='pending',ready=0,reason='',attempts=0,manual=0,rescan_id=excluded.rescan_id
                    WHERE ai_jobs.state='cancelled'""",
                    ((rid, OPERATION, POLICY_VERSION, run) for rid in revision_ids))
            self._finish_rescans(self.db)
        return run

    def active_rescan(self):
        return self.db.execute("SELECT id,state FROM ai_rescans WHERE state IN ('active','paused') "
                               "ORDER BY created DESC LIMIT 1").fetchone()

    def rescan_status(self):
        record = self.db.execute("SELECT id,state FROM ai_rescans ORDER BY created DESC LIMIT 1").fetchone()
        if not record:
            return None, Counter()
        return record, Counter(dict(self.db.execute("SELECT state,COUNT(*) FROM ai_jobs "
                                                   "WHERE rescan_id=? GROUP BY state", (record[0],))))

    def control_rescan(self, run, state):
        if state not in {"active", "paused", "cancelled"}:
            raise ValueError("Unknown historical pass state")
        with self.db:
            changed = self.db.execute("UPDATE ai_rescans SET state=? WHERE id=? AND state IN ('active','paused')",
                                      (state, run)).rowcount
            if not changed:
                return
            if state == "cancelled":
                self.db.execute("UPDATE ai_jobs SET state='cancelled',token='' WHERE rescan_id=? "
                                "AND state IN ('pending','running','failed')", (run,))
            elif state == "paused":
                self.db.execute("UPDATE ai_jobs SET state='pending',token='' WHERE rescan_id=? "
                                "AND state='running'", (run,))

    @staticmethod
    def _finish_rescans(db):
        db.execute("""UPDATE ai_rescans SET state='complete' WHERE state IN ('active','paused')
                       AND NOT EXISTS (SELECT 1 FROM ai_jobs j WHERE j.rescan_id=ai_rescans.id
                           AND j.state IN ('running','pending','failed'))""")
