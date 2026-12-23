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
            if not source and missing:
                # Filesystem IDs are only meaningful within the same root and scan.
                for old in missing:
                    if identity and old["identity"] == identity:
                        source = old
                        break
            if not source:
                same = self.db.execute("""
                    SELECT s.* FROM sources s JOIN revisions r ON r.source_id=s.id
                    WHERE s.root=? AND r.digest=? AND r.rowid=(
                      SELECT MAX(rowid) FROM revisions WHERE source_id=s.id)
                    ORDER BY s.deleted LIMIT 1""", (root, key)).fetchone()
                if same:
                    if same["deleted"] or any(s["id"] == same["id"] for s in missing):
                        source = same
                    else:
                        return None
            if source:
                sid = source["id"]
                self.db.execute("UPDATE sources SET path=?,identity=?,deleted=0 WHERE id=?",
                                (path, identity, sid))
                last = self.db.execute("SELECT digest FROM revisions WHERE source_id=? ORDER BY rowid DESC LIMIT 1",
                                       (sid,)).fetchone()
                if last and last[0] == key:
                    return None
            else:
                sid = uid()
                self.db.execute("INSERT INTO sources VALUES(?,?,?,?,0)", (sid, root, path, identity))
            rid, captured = uid(), now()
            self.db.execute("INSERT INTO revisions VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (rid, sid, path, speaker, written or captured, int(uncertain), captured,
                             body, key, int(sensitive(body))))
        self.index = None
        return rid

    def reconcile(self, root, scan):
        missing = [s for s in self.db.execute("SELECT * FROM sources WHERE root=? AND deleted=0", (str(root),))
                   if s["path"] not in scan.present] if scan.complete else []
        added = []
        for f in scan.files:
            rid = self.capture(f.path, f.body, root=root, written=f.written, identity=f.identity, missing=missing)
            if rid:
                added.append(rid)
            if missing:
                missing = [s for s in missing if not self.db.execute(
                    "SELECT 1 FROM sources WHERE id=? AND path=?", (s["id"], f.path)).fetchone()]
        # A newly named file may still be on its first probe. Preserve its file
        # identity for the next poll, including a rename concurrent with an edit.
        if not scan.pending:
            with self.db:
                self.db.executemany("UPDATE sources SET deleted=1 WHERE id=? AND path=?",
                                    [(s["id"], s["path"]) for s in missing])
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
