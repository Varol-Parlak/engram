"""SQLite is authoritative. The in-memory passage index can always be discarded."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from uuid import uuid4

from . import search


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def uid():
    return uuid4().hex


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def passages(body):
    for match in re.finditer(r"\S[^\r\n]*", body):
        yield match.start(), match[0].rstrip()


def sensitive(body):
    return bool(re.search(r"(?i)(?:password|parola|şifre|api[_ -]?key|secret|token)\s*[:=]\s*\S+"
                          r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-|ghp_)[\w-]{16,}", body))


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sources(
 id TEXT PRIMARY KEY, root TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
 identity TEXT, deleted INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS revisions(
 id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
 origin TEXT NOT NULL, speaker TEXT NOT NULL, written TEXT NOT NULL, uncertain INTEGER NOT NULL,
 captured TEXT NOT NULL, body TEXT NOT NULL, digest TEXT NOT NULL, warning INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS by_source ON revisions(source_id);
CREATE INDEX IF NOT EXISTS by_digest ON revisions(digest);
CREATE TABLE IF NOT EXISTS events(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT NOT NULL,
 action TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ignored(root TEXT NOT NULL, token TEXT PRIMARY KEY);
PRAGMA user_version=1;
"""


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA trusted_schema=OFF")
        self.db.execute("PRAGMA secure_delete=ON")
        if self.db.execute("PRAGMA user_version").fetchone()[0] > 1:
            self.db.close()
            raise ValueError("Newer database format. Upgrade Engram first.")
        self.db.executescript(SCHEMA)
        self.index = None

    def close(self):
        self.db.close()

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))

    def capture(self, path, body, *, root="", written=None, identity="", speaker="user",
                uncertain=True, missing=()):
        """Return a new revision ID or None. Never open the source for writing."""
        path, root = str(path), str(root)
        key = digest(body)
        if self.db.execute("SELECT 1 FROM ignored WHERE token IN (?,?)",
                           (digest(path), digest(root + key))).fetchone():
            return None
        with self.db:
            source = self.db.execute("SELECT * FROM sources WHERE path=?", (path,)).fetchone()
            if not source and identity:
                matches = [old for old in missing if old["root"] == root and old["identity"] == identity]
                if len(matches) == 1:
                    source = matches[0]
            same = []
            if not source:
                same = self.db.execute("""
                    SELECT s.* FROM sources s JOIN revisions r ON r.source_id=s.id
                    WHERE s.root=? AND r.digest=? AND r.rowid=(
                      SELECT MAX(rowid) FROM revisions WHERE source_id=s.id)
                    """, (root, key)).fetchall()
                missing_ids = {old["id"] for old in missing}
                matches = [old for old in same if old["id"] in missing_ids]
                same = [old for old in same if not old["deleted"]]
                if len(matches) == 1 and all(old["id"] in missing_ids for old in same):
                    source = matches[0]
            if source:
                sid = source["id"]
                self.db.execute("UPDATE sources SET path=?,identity=?,deleted=0 WHERE id=?",
                                (path, identity, sid))
                last = self.db.execute("SELECT digest FROM revisions WHERE source_id=? ORDER BY rowid DESC LIMIT 1",
                                       (sid,)).fetchone()
                if last and last[0] == key:
                    return None
                baseline = f"capture-baseline:{sid}"
                if not last and self.get(baseline) == key:
                    return None
                if not last:
                    self.db.execute("DELETE FROM settings WHERE key=?", (baseline,))
            else:
                sid = uid()
                self.db.execute("INSERT INTO sources VALUES(?,?,?,?,0)", (sid, root, path, identity))
                if same:
                    # Track the copy's own baseline so later edits have their own history.
                    self.db.execute("INSERT INTO settings VALUES (?,?)",
                                    (f"capture-baseline:{sid}", json.dumps(key)))
                    return None
            rid, captured = uid(), now()
            self.db.execute("INSERT INTO revisions VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (rid, sid, path, speaker, written or captured, int(uncertain), captured,
                             body, key, int(sensitive(body))))
        self.index = None
        return rid

    def reconcile(self, root, scan):
        root = str(root)
        sources = self.db.execute("SELECT * FROM sources WHERE root=?", (root,)).fetchall()
        paths = {s["path"] for s in sources}
        missing = [s for s in sources if s["path"] not in scan.present] if scan.complete else []
        pending_key = f"capture-pending:{root}"
        previous = self.get(pending_key, {})
        previous_paths = set(previous.get("paths", []))
        previous_ids = set(previous.get("sources", []))
        pending_paths = scan.present - paths - {f.path for f in scan.files} if scan.pending else set()
        missing = [s for s in missing if not s["deleted"] or s["id"] in previous_ids]
        missing_identities = {s["identity"] for s in missing if s["identity"]}
        # Reconcile existing paths and identifiable moves before comparing new copies by content.
        files = sorted(scan.files, key=lambda f: f.path not in paths and f.identity not in missing_identities)
        added = []
        for f in files:
            # A file still on its first probe could be the actual rename target.
            candidates = [] if f.path in paths else [
                s for s in missing if (not s["deleted"] or f.path in previous_paths)
                and (not pending_paths or s["identity"] == f.identity)
            ]
            rid = self.capture(f.path, f.body, root=root, written=f.written, identity=f.identity, missing=candidates)
            if rid:
                added.append(rid)
            if candidates:
                moved = self.db.execute("SELECT id FROM sources WHERE path=?", (f.path,)).fetchone()
                if moved:
                    missing = [s for s in missing if s["id"] != moved["id"]]
        if scan.complete:
            # A complete listing establishes absence even when an unrelated note is offline.
            # Match already deleted sources only to possible targets observed at removal.
            removed = [(s["id"], s["path"]) for s in missing if not s["deleted"]]
            pending_ids = {sid for sid, _ in removed}
            if pending_paths & previous_paths:
                pending_ids.update(s["id"] for s in missing if s["id"] in previous_ids)
            with self.db:
                self.db.executemany("UPDATE sources SET deleted=1 WHERE id=? AND path=?", removed)
                if pending_paths and pending_ids:
                    waiting = {"paths": sorted(pending_paths), "sources": sorted(pending_ids)}
                    if waiting != previous:
                        self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",
                                        (pending_key, json.dumps(waiting)))
                elif previous:
                    self.db.execute("DELETE FROM settings WHERE key=?", (pending_key,))
        return added

    def revisions(self):
        return [dict(r) for r in self.db.execute("""
            SELECT r.*,s.path,s.root,s.deleted FROM revisions r JOIN sources s ON r.source_id=s.id
            ORDER BY r.written DESC,r.rowid DESC""")]

    def rebuild(self):
        index = search.SearchIndex()
        self.locations = {}
        for row in self.revisions():
            for offset, text in passages(row["body"]):
                key = f"{row['id']}:{offset}"
                index.add(key, text)
                self.locations[key] = row["id"], offset, text
        self.index = index

    def find(self, query="", *, source="", since="", until="", ids=None, limit=200):
        if self.index is None:
            self.rebuild()
        rows = {r["id"]: r for r in self.revisions() if source.casefold() in r["path"].casefold()
                and (not since or r["written"][:10] >= since) and (not until or r["written"][:10] <= until)
                and (ids is None or r["id"] in ids)}
        keys = self.index.rank(query) if query.strip() else self.locations.keys()
        results = []
        for key in keys:
            rid, offset, passage = self.locations[key]
            if rid in rows:
                results.append(dict(rows[rid], offset=offset, passage=passage))
                if limit and len(results) >= limit:
                    break
        return results

    def backup(self, destination):
        dest = Path(destination)
        if dest.resolve() == self.path.resolve():
            raise ValueError("Choose a separate backup file")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(delete=False, dir=dest.parent) as tmp:
            temp = Path(tmp.name)
        try:
            with closing(sqlite3.connect(temp)) as output:
                self.db.backup(output)
                validate(output)
            os.replace(temp, dest)
        finally:
            temp.unlink(missing_ok=True)


def validate(db):
    db.execute("PRAGMA trusted_schema=OFF")
    if (db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or db.execute("PRAGMA foreign_key_check").fetchone()
            or db.execute("PRAGMA user_version").fetchone()[0] != 1):
        raise ValueError("Damaged or incompatible backup")
    for table in ("sources", "revisions", "settings", "events", "ignored"):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            raise ValueError("Incomplete backup")


def restore(backup, destination):
    """Restore into a closed database, importing only data into the known schema."""
    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(delete=False, dir=dest.parent) as tmp:
        temp = Path(tmp.name)
    try:
        with closing(sqlite3.connect(Path(backup).resolve().as_uri() + "?mode=ro", uri=True)) as src:
            validate(src)
            with closing(Store(temp)) as target, target.db:
                for name in ("sources", "revisions", "settings", "events", "ignored"):
                    rows = src.execute(f"SELECT * FROM {name}")
                    marks = ",".join("?" for _ in rows.description)
                    target.db.executemany(f"INSERT INTO {name} VALUES({marks})", rows)
                validate(target.db)
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)
