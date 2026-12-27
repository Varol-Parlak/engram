"""SQLite is authoritative. The in-memory passage index can always be discarded."""
from collections import OrderedDict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
from time import monotonic
from urllib.parse import unquote
from uuid import uuid4

from . import search, threads
from .evidence import Exclusions, evidence_id, fingerprint


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def uid():
    return uuid4().hex


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def passages(body):
    for match in re.finditer(r"\S[^\r\n]*", body):
        yield match.start(), match[0].rstrip()


_LIST_OR_CODE = re.compile(r"(?:[-+*]|\d+[.)])\s|```|~~~|\|")


def blocks(body, max_chars=700):
    """Yield bounded, verbatim paragraphs, keeping Markdown introductions with their content."""
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    start = None
    previous = ""
    end = 0
    for offset, line in passages(body):
        if start is not None:
            blank = body.count("\n", end, offset) > 1 or body.count("\r", end, offset) > 1
            continuation = (previous.startswith("#") or previous.endswith((":", "?"))
                            or _LIST_OR_CODE.match(line))
            if offset + len(line) - start > max_chars or line.startswith("#") or (blank and not continuation):
                yield start, body[start:end]
                start = None
        end = offset + len(line)
        while end - offset > max_chars:
            stop = offset + max_chars
            cut = body.rfind(" ", offset + max_chars // 2, stop + 1)
            stop = cut if cut > offset else stop
            yield offset, body[offset:stop]
            offset = stop
            while offset < end and body[offset].isspace():
                offset += 1
        if start is None and offset < end:
            start = offset
        previous = line
    if start is not None:
        yield start, body[start:end]


_FTS_LOCK = threading.Lock()
_FTS_CACHE: OrderedDict[tuple[str, int, int], "_FtsPassageIndex"] = OrderedDict()
_FTS_CACHE_MAX = 2


def _file_identity(path: Path) -> tuple[str, int, int]:
    resolved = Path(path).resolve()
    info = resolved.stat()
    return str(resolved), info.st_dev, info.st_ino


def _evict_fts(path: Path) -> None:
    try:
        target = str(Path(path).resolve())
    except OSError:
        return
    with _FTS_LOCK:
        stale = [key for key in _FTS_CACHE if key[0] == target]
        for key in stale:
            _FTS_CACHE.pop(key).close()


def _fts_norm(text: str) -> str:
    return text.replace("I", "i").replace("İ", "i").replace("ı", "i")


def _fts_term(token: str, *, prefix: bool = False) -> str:
    escaped = token.replace('"', '""')
    return f'"{escaped}"*' if prefix else f'"{escaped}"'


def _fts_stem(forms):
    # "policies" produces both "polici" and "policy". Search their common
    # prefix in either direction, then validate the forms during re-ranking.
    prefixes = (form[:-1] if len(form) >= 3 and form.endswith("y") else form for form in forms)
    stem = min(prefixes, key=lambda form: (len(form), form))
    return _fts_term(stem, prefix=len(stem) >= 3 or stem == "ev" or stem not in forms)


def _fts_query(query_words: dict[str, set[str]], query_concepts: dict[int, float], *, require_all=False) -> str:
    clauses = list(dict.fromkeys(_fts_stem(forms) for forms in query_words.values()))
    if require_all:
        return " AND ".join(clauses)
    for concept_id in query_concepts:
        for alias in search._CONCEPTS[concept_id]:
            parts = alias.split()
            tokens = []
            for part in parts:
                if len(part) > 3 and part.endswith("y"):
                    tokens.append(_fts_term(part[:-1], prefix=True))
                elif len(part) >= 3:
                    tokens.append(_fts_term(part, prefix=True))
                else:
                    tokens.append(_fts_term(part))
            if len(tokens) == 1:
                clauses.append(tokens[0])
            else:
                clauses.append("(" + " AND ".join(tokens) + ")")
    return " OR ".join(dict.fromkeys(clauses))


class _FtsPassageIndex:
    """In-memory SQLite FTS5 passage index for fast candidate lookup without disk plaintext."""

    def __init__(self, store: "Store", signature: tuple):
        self.signature = signature
        self.lock = threading.Lock()
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        try:
            self.db.execute(
                "CREATE VIRTUAL TABLE passages USING fts5("
                "rid UNINDEXED, off UNINDEXED, ord UNINDEXED, written UNINDEXED, raw UNINDEXED, norm, title, "
                "tokenize='unicode61 remove_diacritics 2')"
            )
            hidden = store.history_sources()
            exclusions = store._exclusions()
            rows = store.db.execute(
                "SELECT id, source_id, written, body, origin FROM revisions ORDER BY written DESC, rowid DESC"
            )

            def entries():
                self.total_docs = 0
                for rid, sid, written, body, origin in rows:
                    if sid in hidden:
                        continue
                    day = written[:10]
                    # Index the title portion of the label, omitting generic "Turn N" tokens.
                    title = threads.thread_title(origin)
                    if title and (sensitive(origin) or any(exclusions.copied(title))):
                        title = ""
                    for offset, raw in blocks(body):
                        yield (rid, offset, self.total_docs, day, raw, _fts_norm(raw), _fts_norm(title))
                        self.total_docs += 1

            self.db.executemany(
                "INSERT INTO passages(rid, off, ord, written, raw, norm, title) VALUES (?,?,?,?,?,?,?)",
                entries(),
            )
        except BaseException:
            self.db.close()
            raise

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def idf_weights(self, query_words):
        if len(query_words) < 2:
            return {word: 1.0 for word in query_words}

        def frequency(word):
            expr = _fts_stem(query_words[word])
            return self.db.execute("SELECT count(*) FROM passages WHERE passages MATCH ?", (expr,)).fetchone()[0]

        with self.lock:
            return search.idf_weights(query_words, frequency, self.total_docs)

    def candidates(self, fts_expr: str, *, since: str = "", until: str = "", limit: int | None = None):
        clauses = ["passages MATCH ?"]
        params: list = [fts_expr]
        if since:
            clauses.append("written >= ?")
            params.append(since)
        if until:
            clauses.append("written <= ?")
            params.append(until)
        sql = (f"SELECT rid, off, ord, raw, title FROM passages WHERE {' AND '.join(clauses)} "
               "ORDER BY bm25(passages, 0, 0, 0, 0, 0, 1.0, 0.45), ord")
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        with self.lock:
            return self.db.execute(sql, params).fetchall()


def sensitive(body):
    return bool(re.search(
        r"(?i)(?:password|passwd|passphrase|parola|şifre|api[_ -]?key|secret|token)"
        r"[\"']?\s*(?:[:=]|\bis\b)\s*\S+|\bbearer\s+[\w.~-]{12,}"
        r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-|gh[pousr]_|github_pat_|glpat-|xox[baprs]-|AKIA)[\w-]{16,}",
        body,
    ))


SCHEMA_VERSION = 3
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

V3_SCHEMA = """
CREATE TABLE message_metadata(
 source_id TEXT PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
 conversation_id TEXT NOT NULL, message_id TEXT NOT NULL, parent_id TEXT NOT NULL,
 UNIQUE(conversation_id, message_id));
CREATE TABLE conversation_heads(conversation_id TEXT PRIMARY KEY, message_id TEXT NOT NULL);
CREATE TABLE privacy_spans(
 revision_id TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL,
 token_count INTEGER NOT NULL, first_token TEXT NOT NULL, fingerprint TEXT NOT NULL,
 excluded_at TEXT NOT NULL, revision_digest TEXT NOT NULL,
 PRIMARY KEY(revision_id, start, end, fingerprint), CHECK(start >= 0 AND end > start));
CREATE TABLE privacy_permissions(
 revision_id TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
 start INTEGER NOT NULL, end INTEGER NOT NULL, granted_at TEXT NOT NULL,
 PRIMARY KEY(revision_id,start,end), CHECK(start >= 0 AND end > start));
"""
V3_TABLES = {
    "message_metadata": ("source_id", "conversation_id", "message_id", "parent_id"),
    "conversation_heads": ("conversation_id", "message_id"),
    "privacy_spans": ("revision_id", "start", "end", "token_count", "first_token", "fingerprint",
                      "excluded_at", "revision_digest"),
    "privacy_permissions": ("revision_id", "start", "end", "granted_at"),
}


def _tables(version):
    tables = dict(V1_TABLES)
    if version >= 2:
        tables.update(V2_TABLES)
    if version >= 3:
        from .work_queue import QUEUE_TABLES
        tables.update(V3_TABLES)
        tables.update(QUEUE_TABLES)
    return tables


def _version(db):
    return db.execute("PRAGMA user_version").fetchone()[0]


def _check_tables(db, version):
    tables = dict(db.execute("SELECT name, type FROM sqlite_master"))
    for table, columns in _tables(version).items():
        if tables.get(table) != "table" or tuple(
            row[1] for row in db.execute(f"PRAGMA table_xinfo({table})")
        ) != columns:
            raise ValueError(f"Invalid database table: {table}")


def _snapshot(db, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(delete=False, dir=dest.parent) as tmp:
        temp = Path(tmp.name)
    try:
        with closing(sqlite3.connect(temp)) as output:
            db.backup(output)
            validate(output)
        os.replace(temp, dest)
        _evict_fts(dest)
    finally:
        temp.unlink(missing_ok=True)


def _upgrade(db, path):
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
        from .work_queue import QUEUE_SCHEMA, migrate_pending

        if version == 0 and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            schema = V1_SCHEMA + V2_SCHEMA + V3_SCHEMA + QUEUE_SCHEMA
        elif version in (1, 2):
            validate(db)
            later_tables = _tables(SCHEMA_VERSION).keys() - _tables(version).keys()
            if any(name.casefold() in later_tables for (name,) in
                   db.execute("SELECT name FROM sqlite_master")):
                raise ValueError("Database contains a later schema without a matching version")
            dest = path.with_name(f"{path.stem}.pre-v{SCHEMA_VERSION}-{uid()}.db")
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as original:
                _snapshot(original, dest)
            schema = (V2_SCHEMA if version == 1 else "") + V3_SCHEMA + QUEUE_SCHEMA
        else:
            raise ValueError("Damaged or incompatible database")
        # executescript commits an open transaction before running its statements.
        for statement in schema.strip().rstrip(";").split(";"):
            if statement.strip():
                db.execute(statement)
        db.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", (
            ("privacy_library", json.dumps(uid())), ("privacy_generation", json.dumps(uid())),
        ))
        if version in (1, 2):
            migrate_pending(db)
        db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    return version in (1, 2)


class Store:
    _batch_remaining = None

    @classmethod
    def reader(cls, path):
        """Open an existing library for an isolated background read, without migrations."""
        store = cls.__new__(cls)
        store.path = Path(path)
        info = store.path.stat()
        store._read_identity = info.st_dev, info.st_ino
        store.db = sqlite3.connect(store.path.resolve().as_uri() + "?mode=ro", uri=True)
        store.db.row_factory = sqlite3.Row
        store.db.execute("PRAGMA trusted_schema=OFF")
        store.db.execute("PRAGMA query_only=ON")
        store.index = None
        store._exclusion_cache = None
        return store

    def __init__(self, path):
        self.path = Path(path)
        self._read_identity = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA trusted_schema=OFF")
            self.db.execute("PRAGMA secure_delete=ON")
            migrated = _upgrade(self.db, self.path)
            self.db.execute("CREATE INDEX IF NOT EXISTS by_origin ON revisions(origin)")
            if migrated:
                from .intelligence import discard
                try:
                    discard(self)
                except (OSError, sqlite3.Error):
                    # A sidecar created by an older embedding policy cannot be queried by this version.
                    pass
        except BaseException:
            self.db.close()
            raise
        self.index = None
        self._exclusion_cache = None

    def close(self):
        self.db.close()

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))

    def ai_epoch(self):
        """Snapshot identity for results derived from this library."""
        if self._read_identity is not None and not self._current_file():
            return None
        return self.get("privacy_library"), self.get("privacy_generation")

    def ai_available(self):
        return (self._read_identity is None or self._current_file()) and not self.get("privacy_pause")

    def _current_file(self):
        try:
            info = self.path.stat()
        except OSError:
            return False
        return (info.st_dev, info.st_ino) == self._read_identity

    def invalidate_ai(self):
        self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",
                        ("privacy_generation", json.dumps(uid())))

    def resume_ai(self):
        """Acknowledge the privacy-history gap shown by the restore UI."""
        with self.db:
            self.db.execute("DELETE FROM settings WHERE key='privacy_pause'")
            self.invalidate_ai()

    def _exclusions(self):
        epoch = self.ai_epoch()
        if self._exclusion_cache is None or self._exclusion_cache[0] != epoch:
            spans = self.db.execute("SELECT revision_id,start,end,token_count,first_token,fingerprint FROM privacy_spans")
            self._exclusion_cache = (epoch, Exclusions(spans))
        return self._exclusion_cache[1]

    def ai_text(self, text, *, evidence=()):
        if not self.ai_available() or sensitive(text):
            return False
        copied = list(self._exclusions().copied(text))
        return all(any(self._permitted_quote(proof, text[start:end]) for proof in evidence)
                   for start, end, _ in copied)

    def _permitted_quote(self, proof, excerpt):
        revision_id = proof.get("revision_id")
        start, end = proof.get("start"), proof.get("end")
        quote = proof.get("quote", "")
        if type(start) is not int or type(end) is not int or excerpt not in quote:
            return False
        body = self._ai_source(revision_id)
        return bool(body and body[start:end] == quote and self._permissions(revision_id)
                    and self.ai_span(revision_id, start, end))

    def _permissions(self, revision_id):
        return self.db.execute("SELECT start,end FROM privacy_permissions WHERE revision_id=?",
                               (revision_id,)).fetchall()

    def history_sources(self, *, enabled=True, whole_only=False):
        # True applies to future turns in this thread too. "exchange" stays source-local.
        value = "true" if enabled else "false"
        return {row[0].removeprefix("chat-history:") for row in self.db.execute(
            "SELECT key FROM settings WHERE key GLOB 'chat-history:*' AND value IN (?,?)",
            (value, '"exchange"' if enabled and not whole_only else value))}

    def _ai_source(self, revision_id):
        if not self.ai_available():
            return None
        row = self.db.execute("""SELECT body,warning FROM revisions r WHERE id=?
            AND NOT EXISTS (SELECT 1 FROM settings WHERE key='chat-history:' || r.source_id
                            AND value IN ('true','"exchange"'))
        """, (revision_id,)).fetchone()
        return row[0] if row and not row[1] and not sensitive(row[0]) else None

    def ai_span(self, revision_id, start=0, end=None):
        body = self._ai_source(revision_id)
        if body is None:
            return False
        end = len(body) if end is None else end
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(body):
            return False
        return all(right <= start or left >= end
                   for left, right in self._exclusions().intervals(revision_id, body, self._permissions(revision_id)))

    def ai_segments(self, revision_id):
        body = self._ai_source(revision_id)
        if body is None:
            return []
        return [(start, text) for start, text in
                self._exclusions().segments(revision_id, body, self._permissions(revision_id)) if text.strip()]

    def ai_body(self, revision_id):
        """Eligible text with original offsets preserved for source citations."""
        body = self._ai_source(revision_id)
        if body is None:
            return ""
        parts = []
        position = 0
        for start, text in self._exclusions().segments(revision_id, body, self._permissions(revision_id)):
            parts.extend((" " * (start - position), text))
            position = start + len(text)
        parts.append(" " * (len(body) - position))
        return "".join(parts)

    evidence_id = staticmethod(evidence_id)

    def forget_span(self, revision_id, start, end):
        return self.forget_spans([(revision_id, start, end)])

    def forget_spans(self, spans):
        rows = []
        stamp = datetime.now(timezone.utc).isoformat()
        for revision_id, start, end in spans:
            row = self.db.execute("SELECT body,digest FROM revisions WHERE id=?", (revision_id,)).fetchone()
            if (row is None or type(start) is not int or type(end) is not int
                    or not 0 <= start < end <= len(row[0]) or not row[0][start:end].strip()):
                raise ValueError("Choose a valid source passage to forget.")
            rows.append((revision_id, start, end, *fingerprint(row[0][start:end]), stamp, row[1]))
        with self.db:
            result = self.db.executemany("INSERT OR IGNORE INTO privacy_spans VALUES (?,?,?,?,?,?,?,?)", rows)
            if result.rowcount:
                self._revoke_permissions()
                self.invalidate_ai()
        if result.rowcount:
            from .intelligence import prune_excluded
            prune_excluded(self)
        return bool(result.rowcount)

    def _revoke_permissions(self):
        exclusions = Exclusions(self.db.execute("""
            SELECT revision_id,start,end,token_count,first_token,fingerprint FROM privacy_spans
        """))
        rows = self.db.execute("""SELECT p.*,r.body FROM privacy_permissions p JOIN revisions r
                                  ON r.id=p.revision_id""").fetchall()
        for revision_id, start, end, granted, body in rows:
            for left, right, checksum in exclusions.copied(body):
                if left >= end or right <= start:
                    continue
                if self.db.execute("SELECT 1 FROM privacy_spans WHERE fingerprint=? AND excluded_at>=?",
                                   (checksum, granted)).fetchone():
                    self.db.execute("DELETE FROM privacy_permissions WHERE revision_id=? AND start=? AND end=?",
                                    (revision_id, start, end))
                    break

    def _check_remember(self, revision_id, start, end):
        body = self._ai_source(revision_id)
        if end is None and body is not None:
            end = len(body)
        if body is None or type(start) is not int or type(end) is not int or not 0 <= start < end <= len(body):
            raise ValueError("Choose a passage in a new user message without a credential warning.")
        candidate = self.db.execute("SELECT * FROM revisions WHERE id=?", (revision_id,)).fetchone()
        checksums = {key for left, right, key in self._exclusions().copied(body) if start <= left and right <= end}
        if candidate["speaker"] != "user" or not checksums or self.ai_span(revision_id, start, end):
            raise ValueError("Choose a complete excluded phrase from a new user message.")
        if "://" in candidate["origin"] and candidate["uncertain"]:
            raise ValueError("Choose a new message with a known writing date.")
        excluded = self.db.execute("""SELECT p.*, r.source_id FROM privacy_spans p
            LEFT JOIN revisions r ON r.id=p.revision_id""")
        if any(row["fingerprint"] in checksums and (row["excluded_at"] >= candidate["captured"]
                or row["excluded_at"] >= candidate["written"]
                or row["revision_digest"] == candidate["digest"] or row["source_id"] == candidate["source_id"])
               for row in excluded):
            raise ValueError("Use a fresh statement written after forgetting. Existing revisions and copies stay excluded.")

    def can_remember(self, revision_id):
        try:
            self._check_remember(revision_id, 0, None)
        except ValueError:
            return False
        return True

    def remember_span(self, revision_id, start, end):
        """Authorize newly supplied evidence while archival copies stay excluded."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._check_remember(revision_id, start, end)
            self.db.execute("INSERT INTO privacy_permissions VALUES (?,?,?,?)",
                            (revision_id, start, end, datetime.now(timezone.utc).isoformat()))
            self.invalidate_ai()

    def _remember_message(self, source_id, thread):
        if thread:
            self.db.execute("""INSERT INTO message_metadata VALUES (?,?,?,?)
                ON CONFLICT(source_id) DO UPDATE SET parent_id=excluded.parent_id
                WHERE excluded.parent_id <> '' AND message_metadata.parent_id <> excluded.parent_id""",
                (source_id, *thread))

    @contextmanager
    def capture_batch(self):
        """Amortize disk syncs on a dedicated import connection only."""
        if self._batch_remaining is not None or self.db.in_transaction:
            raise RuntimeError("Import needs an idle database connection")
        self._batch_remaining = 0
        try:
            with self.db:
                yield
        finally:
            self._batch_remaining = None

    @contextmanager
    def _capture_write(self):
        if self._batch_remaining is None:
            with self.db:
                yield
            return
        if not self.db.in_transaction or not self._batch_remaining or monotonic() >= self._batch_deadline:
            self.db.commit()
            self.db.execute("BEGIN IMMEDIATE")
            self._batch_remaining = 256
            self._batch_deadline = monotonic() + 0.25
        self._batch_remaining -= 1
        # A rejected message must roll back its source, revision and AI job
        # together, without discarding earlier messages in this batch.
        self.db.execute("SAVEPOINT capture_turn")
        try:
            yield
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK TO capture_turn")
            raise
        finally:
            if self.db.in_transaction:
                self.db.execute("RELEASE capture_turn")

    def set_conversation_head(self, conversation_id, message_id):
        with self._capture_write():
            self.db.execute("""INSERT INTO conversation_heads VALUES (?,?) ON CONFLICT(conversation_id)
                DO UPDATE SET message_id=excluded.message_id WHERE conversation_heads.message_id <> excluded.message_id""",
                (conversation_id, message_id))

    def capture(self, path, body, *, root="", written=None, identity="", speaker="user",
                uncertain=True, missing=(), origin=None, deduplicate_history=False, thread=None,
                assess_reference=False, on_capture=None):
        """Return a new revision ID or None. Never open the source for writing."""
        path, root = str(path), str(root)
        key = digest(body)
        if self.db.execute("SELECT 1 FROM ignored WHERE token IN (?,?)",
                           (digest(path), digest(root + key))).fetchone():
            return None
        with self._capture_write():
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
                self._remember_message(sid, thread)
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
                self._remember_message(sid, thread)
                if same:
                    # Track the copy's own baseline so later edits have their own history.
                    self.db.execute("INSERT INTO settings VALUES (?,?)",
                                    (f"capture-baseline:{sid}", json.dumps(key)))
                    return None
            rid, captured = uid(), datetime.now(timezone.utc).isoformat()
            self.db.execute("INSERT INTO revisions VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (rid, sid, origin or path, speaker, written or captured, int(uncertain), captured,
                             body, key, int(sensitive(body))))
            from .work_queue import enroll_capture
            enroll_capture(self.db, rid, speaker, assess_reference=assess_reference and root.startswith("project:"))
            if on_capture is not None:
                on_capture(self.db)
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

    def invalidate_index(self):
        self.index = None
        _evict_fts(self.path)

    def _fts_signature(self):
        rev_count, max_rowid = self.db.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM revisions"
        ).fetchone()
        return (
            rev_count,
            max_rowid,
            self.get("privacy_library"),
            self.get("privacy_generation"),
            tuple(sorted(self.history_sources())),
        )

    def _fts_index(self):
        file_key = _file_identity(self.path)
        sig = self._fts_signature()
        with _FTS_LOCK:
            cached = _FTS_CACHE.get(file_key)
            if cached is not None and cached.signature == sig:
                _FTS_CACHE.move_to_end(file_key)
                return cached
        built = _FtsPassageIndex(self, sig)
        with _FTS_LOCK:
            existing = _FTS_CACHE.get(file_key)
            if existing is not None and existing.signature == sig:
                _FTS_CACHE.move_to_end(file_key)
                built.close()
                return existing
            if existing is not None:
                _FTS_CACHE.pop(file_key).close()
            _FTS_CACHE[file_key] = built
            while len(_FTS_CACHE) > _FTS_CACHE_MAX:
                _, evicted = _FTS_CACHE.popitem(last=False)
                evicted.close()
            return built

    def rebuild(self):
        index = search.SearchIndex()
        self.locations = {}
        hidden = self.history_sources()
        for row in self.revisions():
            if row["source_id"] in hidden:
                continue
            for offset, text in passages(row["body"]):
                key = f"{row['id']}:{offset}"
                index.add(key, text)
                self.locations[key] = row["id"], offset, text
        self.index = index

    def idf_weights(self, query):
        words, _ = search._query_features(query, False)
        if len(words) < 2:
            return {word: 1.0 for word in words}
        return self._fts_index().idf_weights(words)

    def find(self, query="", *, source="", since="", until="", ids=None, limit=200):
        query = query.strip()
        if not query:
            # Browsing recent activity should not tokenize an entire imported archive.
            results = []
            hidden = self.history_sources()
            for row in self.db.execute("""
                SELECT r.*,s.path,s.root,s.deleted FROM revisions r JOIN sources s ON r.source_id=s.id
                ORDER BY r.written DESC,r.rowid DESC"""):
                if (row["source_id"] in hidden or ids is not None and row["id"] not in ids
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
            if len(query) >= 3 and query.startswith('"') and query.endswith('"'):
                literal = search.fold(query[1:-1])
                hidden = self.history_sources()
                results = []
                for row in self.db.execute("""
                    SELECT r.*,s.path,s.root,s.deleted FROM revisions r JOIN sources s ON r.source_id=s.id
                    ORDER BY r.written DESC,r.rowid DESC"""):
                    if (row["source_id"] in hidden or (ids is not None and row["id"] not in ids)
                            or (since and row["written"][:10] < since) or (until and row["written"][:10] > until)
                            or (source and source.casefold() not in row["path"].casefold()
                                and source.casefold() not in unquote(row["origin"]).casefold())):
                        continue
                    if literal not in search.fold(row["body"]):
                        continue
                    for offset, passage in passages(row["body"]):
                        if literal in search.fold(passage):
                            results.append(dict(row, offset=offset, passage=passage))
                            if limit and len(results) >= limit:
                                return results
                return results
            query_words, query_concepts = search._query_features(query, True)
            if not query_words and not query_concepts:
                return []
            fts_expr = _fts_query(query_words, query_concepts)
            if not fts_expr:
                return []
            fts = self._fts_index()
            idf = fts.idf_weights(query_words)
            cap = max(limit * 12, 2000) if limit and ids is None and not source else None
            # Reserve space for multi-term hits before backfilling from the broad
            # query. The same block can occur in both result sets.
            raw_candidates = {}
            expressions = [fts_expr]
            if len(query_words) >= 2:
                expressions.insert(0, _fts_query(query_words, {}, require_all=True))
            for expr in expressions:
                for hit in fts.candidates(expr, since=since, until=until, limit=cap):
                    raw_candidates[hit[2]] = hit
                    if cap and len(raw_candidates) >= cap:
                        break
                if cap and len(raw_candidates) >= cap:
                    break
            rows = {}
            scored = []
            source_cf = source.casefold()

            def fetch_row(rid):
                if rid not in rows:
                    r = self.db.execute("""SELECT r.*,s.path,s.root,s.deleted FROM revisions r
                                            JOIN sources s ON r.source_id=s.id WHERE r.id=?""", (rid,)).fetchone()
                    rows[rid] = r if (r and (not source_cf or source_cf in r["path"].casefold()
                                             or source_cf in unquote(r["origin"]).casefold())
                                      and (not since or r["written"][:10] >= since)
                                      and (not until or r["written"][:10] <= until)) else None
                return rows[rid]

            has_concepts = bool(query_concepts)

            def relevance(text):
                return search._score(query_words, query_concepts, search._passage_features(text, has_concepts), idf)

            title_scores = {"": 0}
            for rid, offset, order, raw, title in raw_candidates.values():
                if ids is not None and rid not in ids:
                    continue
                if source_cf and not fetch_row(rid):
                    continue
                if title not in title_scores:
                    title_scores[title] = relevance(title)
                body_score = relevance(raw)
                # Favor matches spanning both the thread subject and this turn.
                strength = body_score + (0.6 if body_score else 0.45) * title_scores[title]
                if strength > 0:
                    scored.append((-strength, order, rid, offset, raw))
            scored.sort()
            results = []
            for _, _, rid, offset, passage in scored:
                row = fetch_row(rid)
                if not row:
                    continue
                # Single-keyword searches in plain files still highlight each
                # matching line. Chat, Markdown and multi-term hits keep context.
                hits = [(0, passage)]
                if (len(query_words) == 1 and "\n" in passage
                        and not threads.thread_key(row["origin"])
                        and not re.search(r"(?m)^\s*(?:#|[-*+] |\d+[.)] |```)|[:?]\s*\n", passage)):
                    hits = [(i, line) for i, line in passages(passage) if relevance(line)] or hits
                for delta, text in hits:
                    results.append(dict(row, offset=offset + delta, passage=text))
                    if limit and len(results) >= limit:
                        return results
            return results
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
        _snapshot(self.db, dest)


def validate(db):
    db.execute("PRAGMA trusted_schema=OFF")
    version = _version(db)
    if version not in (1, 2, SCHEMA_VERSION):
        raise ValueError("Damaged or incompatible backup")
    _check_tables(db, version)
    if (db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or db.execute("PRAGMA foreign_key_check").fetchone()):
        raise ValueError("Damaged or incompatible backup")
    return version


def _reconcile_restore(target, local):
    source_library = target.get("privacy_library")
    complete = bool(local and source_library and local.get("privacy_library") == source_library
                    and local.ai_available() and target.ai_available())
    if local:
        target.db.executemany("INSERT OR IGNORE INTO ignored VALUES (?,?)",
                              local.db.execute("SELECT * FROM ignored"))
        target.db.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", local.db.execute(
            """SELECT key,value FROM settings WHERE key GLOB 'chat-history:*'
               AND value IN ('true','"exchange"')"""))
        if _version(local.db) >= 3:
            target.db.executemany("""INSERT INTO privacy_spans VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(revision_id,start,end,fingerprint) DO UPDATE
                SET excluded_at=MAX(privacy_spans.excluded_at,excluded.excluded_at)""",
                local.db.execute("SELECT * FROM privacy_spans"))
            if complete:
                target.db.executemany("""INSERT OR REPLACE INTO privacy_permissions
                    SELECT ?,?,?,? WHERE EXISTS (SELECT 1 FROM revisions WHERE id=?)""",
                    ((*tuple(row), row[0]) for row in local.db.execute("SELECT * FROM privacy_permissions")))
        from .purge import reconcile_erased_sources
        reconcile_erased_sources(target)
    if not complete:
        reason = "This backup has no verified local privacy history. Review the restored sources before resuming AI."
        target.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", ("privacy_pause", json.dumps(reason)))
        target.db.execute("DELETE FROM privacy_permissions")
    else:
        target._revoke_permissions()
    target.invalidate_ai()


def restore(backup, destination, *, local=None):
    """Restore into a closed database, importing only data into the known schema."""
    dest = Path(destination)
    if Path(backup).resolve() == dest.resolve():
        raise ValueError("Choose a backup separate from the live library.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(delete=False, dir=dest.parent) as tmp:
        temp = Path(tmp.name)
    try:
        with closing(sqlite3.connect(Path(backup).resolve().as_uri() + "?mode=ro", uri=True)) as src:
            src.execute("BEGIN")
            version = validate(src)
            with closing(Store(temp)) as target, target.db:
                tables = _tables(version)
                for name, columns in tables.items():
                    if name == "revisions":
                        columns = ("rowid",) + columns
                    names = ",".join(columns)
                    selection = "action,0" if name == "automation" else names
                    rows = src.execute(f"SELECT {selection} FROM {name}")
                    marks = ",".join("?" for _ in columns)
                    insert = "INSERT OR REPLACE" if name == "settings" else "INSERT"
                    target.db.executemany(f"{insert} INTO {name}({names}) VALUES({marks})", rows)
                seq = src.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
                if seq is not None:
                    target.db.execute("DELETE FROM sqlite_sequence WHERE name='events'")
                    target.db.execute("INSERT INTO sqlite_sequence VALUES('events',?)", seq)
                if version < SCHEMA_VERSION:
                    from .work_queue import migrate_pending
                    migrate_pending(target.db)
                if local is None and dest.is_file() and dest.stat().st_size:
                    with closing(Store.reader(dest)) as previous:
                        try:
                            validate(previous.db)
                        except (ValueError, sqlite3.DatabaseError):
                            _reconcile_restore(target, None)
                        else:
                            _reconcile_restore(target, previous)
                else:
                    _reconcile_restore(target, local)
                validate(target.db)
        os.replace(temp, dest)
        _evict_fts(dest)
    finally:
        temp.unlink(missing_ok=True)
