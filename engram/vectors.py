"""Discardable SQLite sidecar for local embedding search."""

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
import sqlite3
import struct
import sys
from typing import Iterable
from uuid import uuid4


CHUNK_SIZE = 1400
CHUNK_OVERLAP = 200
BATCH_SIZE = 16
INDEX_VERSION = 3


@dataclass(frozen=True)
class Document:
    """Context affects each embedding, but never the offsets in the original body."""
    body: str
    context: str = ""

    def digest(self):
        # Frame the prefix separately so moving text between fields invalidates
        # the cache even when the concatenated strings are identical.
        checksum = hashlib.sha256()
        if self.context:
            prefix = self.context.encode("utf-8")
            checksum.update(b"\xff" + len(prefix).to_bytes(8) + prefix)
        checksum.update(self.body.encode("utf-8"))
        return checksum.hexdigest()

    def chunk(self, offset):
        passage = self.body[offset:offset + CHUNK_SIZE]
        return self.context + "\n" + passage if self.context else passage


def _chunk_offsets(body):
    start = 0
    while start < len(body):
        end = min(start + CHUNK_SIZE, len(body))
        if body[start:end].strip():
            yield start
        if end == len(body):
            break
        start = end - CHUNK_OVERLAP


def _signature(model):
    fingerprint = getattr(model, "EMBED_FINGERPRINT", "")
    return f"{INDEX_VERSION}:{CHUNK_SIZE}:{CHUNK_OVERLAP}:{model.EMBED_MODEL}:{fingerprint}"


def _normalized_blob(vector):
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or not norm:
        raise ValueError("Invalid embedding norm")
    return struct.pack(f"<{len(vector)}f", *(value / norm for value in vector))


def _embed_batch(model, texts, guard=None):
    if guard is not None and not guard():
        raise ValueError("Privacy settings changed during indexing")
    try:
        vectors = model.embed(texts)
        if len(vectors) != len(texts):
            raise model.ModelError("Embedding response has the wrong length")
    except model.ModelUnavailable:
        raise
    except model.ModelError:
        if len(texts) > 1:
            midpoint = len(texts) // 2
            return _embed_batch(model, texts[:midpoint], guard) + _embed_batch(model, texts[midpoint:], guard)
        if guard is not None and not guard():
            raise ValueError("Privacy settings changed during indexing")
        try:
            vectors = model.embed(texts)
            if len(vectors) != 1:
                return [None]
        except model.ModelUnavailable:
            raise
        except model.ModelError:
            return [None]

    blobs = []
    for vector in vectors:
        try:
            blobs.append(_normalized_blob(vector))
        except (ValueError, TypeError):
            blobs.append(None)
    return blobs


class VectorIndex:
    def __init__(self, path: Path, *, readonly=False):
        self.path = Path(path)
        if readonly:
            self.db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
            self.db.execute("PRAGMA trusted_schema=OFF")
            self.db.execute("PRAGMA query_only=ON")
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA trusted_schema=OFF")
            self.db.execute("PRAGMA secure_delete=ON")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS properties (name TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS records (
                    key TEXT PRIMARY KEY, digest TEXT NOT NULL, generation TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS contexts (
                    target TEXT PRIMARY KEY, provenance TEXT NOT NULL, description TEXT NOT NULL,
                    signature TEXT NOT NULL, vector BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chunks (
                    key TEXT NOT NULL REFERENCES records(key) ON DELETE CASCADE,
                    offset INTEGER NOT NULL,
                    failed INTEGER NOT NULL DEFAULT 0,
                    vector BLOB,
                    PRIMARY KEY (key, offset)
                );
            """)
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def sync(self, records: dict[str, str | Document], *, limit: int | None = None) -> dict:
        """Reconcile a full snapshot and embed at most limit pending chunks."""
        def load(key):
            value = records[key]
            return Document(value) if isinstance(value, str) else value

        self.reconcile({key: load(key).digest() for key in records}, load)
        return self.embed_pending(load, limit)

    def reconcile(self, digests, load, *, partial=False):
        """Read text only for new or changed records."""
        from . import local_model

        signature = _signature(local_model)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            current = self.db.execute("SELECT value FROM properties WHERE name='signature'").fetchone()
            if current != (signature,):
                if partial:
                    raise ValueError("A changed embedding model needs a full index refresh.")
                self.db.execute("DELETE FROM records")
                self.db.execute("DELETE FROM properties WHERE name='thresholds'")
                self.db.execute("INSERT OR REPLACE INTO properties VALUES ('signature', ?)", (signature,))
            if partial:
                stored = {key: row[0] for key in digests if (row := self.db.execute(
                    "SELECT digest FROM records WHERE key=?", (key,)).fetchone())}
            else:
                stored = dict(self.db.execute("SELECT key, digest FROM records"))
            invalid = (key for key, digest in stored.items() if digests.get(key) != digest)
            self.db.executemany("DELETE FROM records WHERE key=?", ((key,) for key in invalid))
            for key in digests:
                if stored.get(key) == digests[key]:
                    continue
                self.db.execute("INSERT INTO records VALUES (?, ?, ?)", (key, digests[key], uuid4().hex))
                self.db.executemany("INSERT INTO chunks (key, offset) VALUES (?, ?)",
                                    ((key, offset) for offset in _chunk_offsets(load(key).body)))

    def _counts(self):
        total, indexed, failed = self.db.execute("""
            SELECT COUNT(*), COUNT(vector), COALESCE(SUM(failed), 0) FROM chunks
        """).fetchone()
        return {"total": total, "indexed": indexed, "pending": total - indexed - failed, "failed": failed}

    def embed_pending(self, load, limit, *, guard=None, on_progress=None):
        from . import local_model

        pending = self.db.execute("""
            SELECT c.key, c.offset, r.generation, r.digest FROM chunks c JOIN records r USING (key)
            WHERE c.vector IS NULL AND c.failed=0 ORDER BY c.key, c.offset LIMIT ?
        """, (-1 if limit is None else max(0, limit),)).fetchall()
        if on_progress is not None and pending:
            on_progress(self._counts())
        for start in range(0, len(pending), BATCH_SIZE):
            batch = pending[start:start + BATCH_SIZE]
            rows, texts = [], []
            for key, offset, generation, expected in batch:
                document = load(key)
                if document.digest() != expected:
                    continue
                rows.append((key, offset, generation))
                texts.append(document.chunk(offset))
            if not texts:
                continue
            if guard is not None and not guard():
                raise ValueError("Privacy settings changed during indexing")
            vectors = _embed_batch(local_model, texts, guard)
            if guard is not None and not guard():
                raise ValueError("Privacy settings changed during indexing")
            with self.db:
                self.db.executemany("""
                    UPDATE chunks SET vector=?, failed=?
                    WHERE key=? AND offset=? AND vector IS NULL AND failed=0
                    AND EXISTS (SELECT 1 FROM records WHERE key=chunks.key AND generation=?)
                """, ((vector, vector is None, *row) for row, vector in zip(rows, vectors)))
            if on_progress is not None:
                on_progress(self._counts())

        return self._counts()

    def search(self, query: str, limit: int = 100, *, allowed=None, guard=None,
               diverse=False) -> list[tuple[str, int, float]]:
        return self.search_many([query], limit, allowed=allowed, guard=guard, diverse=diverse)[0]

    def search_many(self, queries, limit=120, *, allowed=None, guard=None, diverse=True, context=None):
        """One embedding request and one ordered scan, with per-query diversity."""
        from . import local_model
        from .store import sensitive
        from .threads import privileged

        empty = [[] for _ in queries]
        if (not queries or limit <= 0 or (guard and not guard()) or
                any(not q.strip() or sensitive(q) or privileged(q) for q in queries)):
            return empty
        signature = _signature(local_model)
        eligible = """
            FROM chunks JOIN records USING(key) WHERE vector IS NOT NULL AND
            (SELECT value FROM properties WHERE name='signature')=?
        """
        include = context and self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='contexts'").fetchone()
        if not include and not self.db.execute("SELECT 1 " + eligible + " LIMIT 1", (signature,)).fetchone():
            return empty
        vectors = local_model.embed(list(queries), query=True)
        if len(vectors) != len(queries):
            raise local_model.ModelError("Embedding response has the wrong length")
        layout = struct.Struct(f"<{len(vectors[0])}f")
        try:
            normalized = [layout.unpack(_normalized_blob(v)) for v in vectors]
        except (ValueError, TypeError, struct.error) as error:
            raise local_model.ModelError("Invalid query embedding") from error
        if guard and not guard():
            return empty
        little = sys.byteorder == "little"
        rows = self.db.execute("SELECT key, offset, vector, digest " + eligible + " ORDER BY key, offset", (signature,))
        scores = [[] for _ in queries]
        for key, offset, blob, checksum in rows:
            if len(blob) == layout.size:
                values = memoryview(blob).cast("f") if little else layout.unpack(blob)
                for vector, scored in zip(normalized, scores):
                    score = math.sumprod(vector, values)
                    scored.append((max(-1.0, min(1.0, score)), key, offset, checksum))
        if guard and not guard():
            return empty
        results = [self._top(scored, limit, allowed, diverse) for scored in scores]
        if include:
            extras = [[] for _ in queries]
            for rid, blob, proof in self.db.execute(
                    "SELECT target,vector,provenance FROM contexts WHERE signature=?", (signature,)):
                if len(blob) != layout.size:
                    continue
                values = layout.unpack(blob)
                for vector, scored in zip(normalized, extras):
                    scored.append((math.sumprod(vector, values), "c:"+rid, 0, proof))
            results.extend(self._top(scored, limit, context, False) for scored in extras)
        return results if guard is None or guard() else empty

    @staticmethod
    def _top(scored, limit, allowed, diverse):
        scored.sort(key=lambda item: item[0], reverse=True)
        result = []
        offsets = {}
        for score, key, offset, checksum in scored:
            # Apply diversity before the global limit. A long reference with
            # hundreds of similar chunks must not crowd out other records.
            previous = offsets.get(key)
            if diverse and previous and (len(previous) == 2 or abs(previous[0] - offset) < CHUNK_SIZE):
                continue
            if allowed is None or allowed(key, checksum):
                if diverse:
                    offsets.setdefault(key, []).append(offset)
                result.append((key, offset, score))
                if len(result) == limit:
                    break
        return result

    def remove(self, keys: Iterable[str]):
        with self.db:
            self.db.executemany("DELETE FROM records WHERE key=?", ((key,) for key in keys))

    def prune(self, allowed):
        self.remove(key for key, checksum in self.db.execute("SELECT key,digest FROM records")
                    if not allowed(key, checksum))

    def retry_failed(self):
        with self.db:
            self.db.execute("UPDATE chunks SET failed=0 WHERE failed=1")

    def thresholds(self):
        """Return calibrated similarity thresholds for the current signature, or model defaults."""
        from . import local_model
        from .local_model import EmbedThresholds, embed_profile

        default = embed_profile(getattr(local_model, "EMBED_MODEL", "")).thresholds
        signature = _signature(local_model)
        current = self.db.execute("SELECT value FROM properties WHERE name='signature'").fetchone()
        if current != (signature,):
            return default
        row = self.db.execute("SELECT value FROM properties WHERE name='thresholds'").fetchone()
        if not row:
            return default
        try:
            data = json.loads(row[0])
            values = tuple(float(data[k]) for k in ("search_min", "semantic_min", "strong_min", "context_min"))
        except (ValueError, TypeError, KeyError):
            return default
        if (all(math.isfinite(v) and 0.0 <= v <= 1.0 for v in values)
                and values[0] <= values[1] <= values[2] <= values[3]):
            return EmbedThresholds(*values)
        return default

    def calibrate(self, *, guard=None):
        """Calibrate similarity cutoffs once per embedding signature and store them."""
        from . import local_model

        signature = _signature(local_model)
        current = self.db.execute("SELECT value FROM properties WHERE name='signature'").fetchone()
        if current == (signature,) and self.db.execute(
                "SELECT 1 FROM properties WHERE name='thresholds'").fetchone():
            return self.thresholds()
        calibrate_fn = getattr(local_model, "calibrate_thresholds", None)
        if calibrate_fn is None or (guard is not None and not guard()):
            return self.thresholds()
        try:
            measured = calibrate_fn()
        except (local_model.ModelError, OSError, TypeError, ValueError):
            return self.thresholds()
        if measured is None or (guard is not None and not guard()):
            return self.thresholds()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT value FROM properties WHERE name='signature'").fetchone() == (signature,):
                self.db.execute("INSERT OR REPLACE INTO properties VALUES ('thresholds', ?)",
                                (json.dumps(measured.to_dict(), separators=(",", ":")),))
        return measured

    def clear(self):
        with self.db:
            self.db.execute("DELETE FROM records")
            self.db.execute("DELETE FROM properties WHERE name='thresholds'")
