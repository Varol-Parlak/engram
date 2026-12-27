"""Discardable SQLite sidecar for local embedding search."""

import hashlib
import heapq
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
    def __init__(self, path: Path):
        self.path = Path(path)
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

    def embed_pending(self, load, limit, *, guard=None):
        from . import local_model

        pending = self.db.execute("""
            SELECT c.key, c.offset, r.generation, r.digest FROM chunks c JOIN records r USING (key)
            WHERE c.vector IS NULL AND c.failed=0 ORDER BY c.key, c.offset LIMIT ?
        """, (-1 if limit is None else max(0, limit),)).fetchall()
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

        total, indexed, failed = self.db.execute("""
            SELECT COUNT(*), COUNT(vector), COALESCE(SUM(failed), 0) FROM chunks
        """).fetchone()
        return {"total": total, "indexed": indexed, "pending": total - indexed - failed, "failed": failed}

    def search(self, query: str, limit: int = 100, *, allowed=None, guard=None,
               diverse=False) -> list[tuple[str, int, float]]:
        from . import local_model
        from .store import sensitive
        from .threads import privileged

        if (limit <= 0 or not query.strip() or sensitive(query) or privileged(query)
                or (guard is not None and not guard())):
            return []
        signature = _signature(local_model)
        eligible = """
            FROM chunks JOIN records USING(key) WHERE vector IS NOT NULL AND
            (SELECT value FROM properties WHERE name='signature')=?
        """
        if not self.db.execute("SELECT 1 " + eligible + " LIMIT 1", (signature,)).fetchone():
            return []
        vectors = local_model.embed([query], query=True)
        if len(vectors) != 1:
            raise local_model.ModelError("Embedding response has the wrong length")
        vector = vectors[0]
        try:
            query_blob = _normalized_blob(vector)
        except (ValueError, TypeError) as error:
            raise local_model.ModelError("Invalid query embedding") from error
        layout = struct.Struct(f"<{len(vector)}f")
        query_vector = layout.unpack(query_blob)
        little_endian = sys.byteorder == "little"
        rows = self.db.execute("SELECT key, offset, vector, digest " + eligible + " ORDER BY key, offset", (signature,))

        if allowed is None and not diverse:
            def matches():
                for key, offset, blob, _ in rows:
                    if len(blob) == layout.size:
                        values = memoryview(blob).cast("f") if little_endian else layout.unpack(blob)
                        score = math.sumprod(query_vector, values)
                        yield key, offset, max(-1.0, min(1.0, score))

            result = heapq.nlargest(limit, matches(), key=lambda match: match[2])
            return result if guard is None or guard() else []

        scored = []
        for key, offset, blob, checksum in rows:
            if len(blob) == layout.size:
                values = memoryview(blob).cast("f") if little_endian else layout.unpack(blob)
                score = math.sumprod(query_vector, values)
                scored.append((max(-1.0, min(1.0, score)), key, offset, checksum))
        scored.sort(key=lambda item: item[0], reverse=True)
        if guard is not None and not guard():
            return []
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
        return result if guard is None or guard() else []

    def remove(self, keys: Iterable[str]):
        with self.db:
            self.db.executemany("DELETE FROM records WHERE key=?", ((key,) for key in keys))

    def prune(self, allowed):
        self.remove(key for key, checksum in self.db.execute("SELECT key,digest FROM records")
                    if not allowed(key, checksum))

    def retry_failed(self):
        with self.db:
            self.db.execute("UPDATE chunks SET failed=0 WHERE failed=1")

    def clear(self):
        with self.db:
            self.db.execute("DELETE FROM records")
