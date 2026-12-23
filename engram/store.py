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
from urllib.parse import unquote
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


SCHEMA_VERSION = 2
V1_SCHEMA = """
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
"""

V2_SCHEMA = """
CREATE TABLE IF NOT EXISTS automation(action TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS automation_reviews(
 seq INTEGER PRIMARY KEY REFERENCES events(seq) ON DELETE CASCADE,
 action TEXT NOT NULL, correct INTEGER NOT NULL);
"""

V1_TABLES = {
    "sources": ("id", "root", "path", "identity", "deleted"),
    "revisions": ("id", "source_id", "origin", "speaker", "written", "uncertain",
                  "captured", "body", "digest", "warning"),
    "settings": ("key", "value"),
    "events": ("seq", "at", "actor", "action", "data"),
    "ignored": ("root", "token"),
}
V2_TABLES = {
    "automation": ("action", "enabled"),
    "automation_reviews": ("seq", "action", "correct"),
}


def _version(db):
    return db.execute("PRAGMA user_version").fetchone()[0]


def _check_tables(db, version):
    tables = dict(db.execute("SELECT name, type FROM sqlite_master"))
    expected = V1_TABLES | V2_TABLES if version == SCHEMA_VERSION else V1_TABLES
    for table, columns in expected.items():
        if tables.get(table) != "table" or tuple(
            row[1] for row in db.execute(f"PRAGMA table_xinfo({table})")
        ) != columns:
            raise ValueError(f"Invalid database table: {table}")


def _upgrade(db):
    if _version(db) == SCHEMA_VERSION:
        _check_tables(db, SCHEMA_VERSION)
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = _version(db)
        if version == SCHEMA_VERSION:
            _check_tables(db, version)
            return
        if version > SCHEMA_VERSION:
            raise ValueError("Newer database format. Upgrade Engram first.")
        if version == 0 and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            schema = V1_SCHEMA + V2_SCHEMA
        elif version == 1:
            validate(db)
            if any(name.casefold() in V2_TABLES for (name,) in
                   db.execute("SELECT name FROM sqlite_master")):
                raise ValueError("Version 1 database contains automation schema")
            schema = V2_SCHEMA
        else:
            raise ValueError("Damaged or incompatible database")
        # executescript commits an open transaction before running its statements.
        for statement in schema.strip().rstrip(";").split(";"):
            db.execute(statement)
        db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


class Store:
    @classmethod
    def reader(cls, path):
        """Open an existing library for an isolated background read, without migrations."""
        store = cls.__new__(cls)
        store.path = Path(path)
        store.db = sqlite3.connect(store.path.resolve().as_uri() + "?mode=ro", uri=True)
        store.db.row_factory = sqlite3.Row
        store.db.execute("PRAGMA trusted_schema=OFF")
        store.db.execute("PRAGMA query_only=ON")
        store.index = None
        return store

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA trusted_schema=OFF")
            self.db.execute("PRAGMA secure_delete=ON")
            _upgrade(self.db)
        except BaseException:
            self.db.close()
            raise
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
                uncertain=True, missing=(), origin=None, deduplicate_history=False):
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
                if deduplicate_history and self.db.execute(
                        "SELECT 1 FROM revisions WHERE source_id=? AND digest=? LIMIT 1", (sid, key)).fetchone():
                    return None
                if (source["path"], source["identity"], source["root"], source["deleted"]) != (path, identity, root, 0):
                    self.db.execute("UPDATE sources SET path=?,identity=?,root=?,deleted=0 WHERE id=?",
                                    (path, identity, root, sid))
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
                            (rid, sid, origin or path, speaker, written or captured, int(uncertain), captured,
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
        query = query.strip()
        if not query:
            # Browsing recent activity should not tokenize an entire imported archive.
            results = []
            for row in self.db.execute("""
                SELECT r.*,s.path,s.root,s.deleted FROM revisions r JOIN sources s ON r.source_id=s.id
                ORDER BY r.written DESC,r.rowid DESC"""):
                if (ids is not None and row["id"] not in ids
                        or since and row["written"][:10] < since or until and row["written"][:10] > until
                        or source and source.casefold() not in row["path"].casefold()
                        and source.casefold() not in unquote(row["origin"]).casefold()):
                    continue
                for offset, passage in passages(row["body"]):
                    results.append(dict(row, offset=offset, passage=passage))
                    if limit and len(results) >= limit:
                        return results
            return results
        if self.index is None:
            self.rebuild()
        if len(query) >= 3 and query.startswith('"') and query.endswith('"'):
            literal = search.fold(query[1:-1])
            keys = (k for k, (_, _, text) in self.locations.items() if literal in search.fold(text))
        else:
            keys = self.index.rank(query)
        rows = {}
        results = []
        for key in keys:
            rid, offset, passage = self.locations[key]
            if ids is not None and rid not in ids:
                continue
            if rid not in rows:
                r = self.db.execute("""SELECT r.*,s.path,s.root,s.deleted FROM revisions r
                                        JOIN sources s ON r.source_id=s.id WHERE r.id=?""", (rid,)).fetchone()
                rows[rid] = r if (r and (source.casefold() in r["path"].casefold()
                                         or source.casefold() in unquote(r["origin"]).casefold())
                                  and (not since or r["written"][:10] >= since)
                                  and (not until or r["written"][:10] <= until)) else None
            if rows[rid]:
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
    version = _version(db)
    if version not in (1, SCHEMA_VERSION):
        raise ValueError("Damaged or incompatible backup")
    _check_tables(db, version)
    if (db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or db.execute("PRAGMA foreign_key_check").fetchone()):
        raise ValueError("Damaged or incompatible backup")
    return version


def restore(backup, destination):
    """Restore into a closed database, importing only data into the known schema."""
    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(delete=False, dir=dest.parent) as tmp:
        temp = Path(tmp.name)
    try:
        with closing(sqlite3.connect(Path(backup).resolve().as_uri() + "?mode=ro", uri=True)) as src:
            src.execute("BEGIN")
            version = validate(src)
            with closing(Store(temp)) as target, target.db:
                tables = V1_TABLES | V2_TABLES if version == SCHEMA_VERSION else V1_TABLES
                for name, columns in tables.items():
                    if name == "revisions":
                        columns = ("rowid",) + columns
                    names = ",".join(columns)
                    selection = "action,0" if name == "automation" else names
                    rows = src.execute(f"SELECT {selection} FROM {name}")
                    marks = ",".join("?" for _ in columns)
                    target.db.executemany(f"INSERT INTO {name}({names}) VALUES({marks})", rows)
                seq = src.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
                if seq is not None:
                    target.db.execute("DELETE FROM sqlite_sequence WHERE name='events'")
                    target.db.execute("INSERT INTO sqlite_sequence VALUES('events',?)", seq)
                validate(target.db)
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)
