"""Connect immutable revisions to a rebuildable local vector index."""
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote

from . import local_model, threads
from .search import fold, score
from .vectors import Document, VectorIndex, CHUNK_SIZE


def _revision_document(store, rid):
    """Use the same eligible body and context for indexing, validation and pruning."""
    body = store.ai_body(rid)
    if not body.strip() or threads.privileged(body):
        return Document("")
    row = store.db.execute("SELECT origin, speaker FROM revisions WHERE id=?", (rid,)).fetchone()
    if not row or row["speaker"] not in {"user", "assistant", "reference"}:
        return Document("")
    origin = row["origin"]
    if not threads.thread_key(origin):
        return Document(body)
    context = []
    title = threads.thread_title(origin)
    if title and store.ai_text(title):
        context.append(title[:160])
    if row["speaker"] == "assistant":
        for turn in threads.adjacent_turns(store, rid):
            if turn["direction"] == -1 and turn["paired"] and turn["speaker"] == "user":
                prompt = turn["body"][:200]
                if store.ai_text(prompt):
                    context.append(prompt)
                break
    return Document(body, "\n".join(context))


def snapshot(store):
    return {"r:" + rid: doc for (rid,) in store.db.execute("SELECT id FROM revisions")
            if (doc := _revision_document(store, rid)).body}


def vector_path(store):
    return store.path.parent / "vectors.sqlite3"


def discard(store):
    path = vector_path(store)
    if path.exists():
        with closing(VectorIndex(path)) as index:
            index.clear()
            from . import contextual
            contextual.prune(store, index)


def _record_validator(store):
    @lru_cache(maxsize=256)
    def permitted(key, checksum):
        if not key.startswith("r:"):
            return False
        doc = _revision_document(store, key[2:])
        return bool(doc.body.strip()) and doc.digest() == checksum

    return permitted


def prune_excluded(store):
    """Discard affected vectors immediately and preserve eligible unchanged vectors."""
    path = vector_path(store)
    if path.exists():
        with closing(VectorIndex(path)) as index:
            index.prune(_record_validator(store))
            from . import contextual
            contextual.prune(store, index)


def synchronize(path, records, limit=32, retry=False):
    with closing(VectorIndex(path)) as index:
        if retry:
            index.retry_failed()
        return index.sync(records, limit=limit)


def index_batch(database, path, reconcile, retry=False, limit=48, epoch=None, *, cancelled=None,
                calibrate=False, on_progress=None):
    """Resume from the sidecar queue without rereading the entire chat archive."""
    from .store import Store

    with closing(Store.reader(database)) as store, closing(VectorIndex(path)) as index:
        epoch = store.ai_epoch() if epoch is None else epoch

        def current():
            return (not (cancelled and cancelled.is_set()) and store.ai_available()
                    and store.ai_epoch() == epoch)

        if not current():
            raise ValueError("Privacy settings changed during indexing")

        @lru_cache(maxsize=2)
        def load(key):
            if cancelled and cancelled.is_set():
                raise ValueError("Indexing was cancelled")
            if key.startswith("r:"):
                return _revision_document(store, key[2:])
            return Document("")

        if retry:
            index.retry_failed()
        if reconcile:
            from . import contextual
            contextual.prune(store, index)
            # Release SQLite's read lock between batches. Holding a cursor
            # throughout a large import would block edits and privacy changes.
            digests = {}
            last = 0
            end = store.db.execute("SELECT COALESCE(MAX(rowid),0) FROM revisions").fetchone()[0]
            while last < end:
                rows = store.db.execute(
                    "SELECT rowid,id FROM revisions WHERE rowid>? AND rowid<=? ORDER BY rowid LIMIT 512",
                    (last, end)).fetchall()
                if not rows:
                    break
                for last, rid in rows:
                    key = "r:" + rid
                    doc = load(key)
                    if doc.body:
                        digests[key] = doc.digest()
            if not current():
                raise ValueError("Privacy settings changed during indexing")
            index.reconcile(digests, load)
        with local_model.request_guard(current):
            stats = index.embed_pending(load, limit, guard=current, on_progress=on_progress)
            if calibrate and stats["pending"] == 0 and stats["indexed"] > 0 and current():
                index.calibrate(guard=current)
            return stats


def lookup(path, query, database=None, epoch=None):
    with closing(VectorIndex(path)) as index:
        if database is None:
            return index.search(query, limit=120, diverse=True)
        from .store import Store

        with closing(Store.reader(database)) as store:
            epoch = store.ai_epoch() if epoch is None else epoch

            def current():
                return store.ai_epoch() == epoch and store.ai_text(query)

            if not current():
                return []
            return index.search(query, limit=120, allowed=_record_validator(store), guard=current,
                                diverse=True)


def search_results(store, query, source="", since="", until="", semantic=(), limit=200, *, thresholds=None):
    """Fuse lexical and cosine ranks. Never resolve hits outside the selected filters."""
    if thresholds is None:
        path = vector_path(store)
        if semantic and path.is_file():
            try:
                with closing(VectorIndex(path, readonly=True)) as index:
                    thresholds = index.thresholds()
            except Exception:
                thresholds = local_model.embed_profile().thresholds
        else:
            thresholds = local_model.embed_profile().thresholds
    lexical = store.find(query, source=source, since=since, until=until, limit=limit)
    query = query.strip()
    if not query:
        return lexical
    exact = len(query) > 2 and query.startswith('"') and query.endswith('"')
    ranked = {}
    weights = {}
    occurrences = {}
    terms = max(1, score(query, query, semantic=False))
    for rank, row in enumerate(lexical):
        ident = ("r:" + row["id"], row["offset"])
        ranked[ident] = row
        repeated = occurrences.get(row["id"], 0)
        # Leave strong literal matches in front, but let a good contextual
        # match beat a passage containing only one generic query term.
        strength = 1.0
        if semantic and not exact and terms > 1:
            strength = 0.5 + 0.5 * score(query, row["passage"], semantic=False) / terms
        weights[ident] = strength / ((3 + rank) * (1 + repeated))
        occurrences[row["id"]] = repeated + 1
    # Bilingual searches interleave their results. Preserve each record's
    # first rank, but take its best chunk across both languages.
    chunks = {}
    for key, offset, similarity in (semantic if not exact else ()):
        if key.startswith("r:") and similarity >= thresholds.search_min and offset >= 0:
            chunks.setdefault(key, []).append((offset, similarity))
    rank = 0
    for key, matches in chunks.items():
        if rank == 60:
            break
        matches.sort(key=lambda hit: hit[1], reverse=True)
        rid = key[2:]
        found = store.db.execute("""SELECT r.*,s.path,s.root,s.deleted FROM revisions r
                                    JOIN sources s ON r.source_id=s.id WHERE r.id=?""", (rid,)).fetchone()
        if not found or (source.casefold() not in found["path"].casefold()
                         and source.casefold() not in unquote(found["origin"]).casefold()):
            continue
        if (since and found["written"][:10] < since) or (until and found["written"][:10] > until):
            continue
        row = dict(found, body=store.ai_body(rid))
        body = row["body"]
        first = None
        for offset, similarity in matches:
            if first is not None and abs(first - offset) < CHUNK_SIZE:
                continue
            passage = body[offset:offset + CHUNK_SIZE]
            if not passage.strip():
                continue
            ident = next((i for i in ranked if i[0] == key and offset <= i[1] < offset + len(passage)),
                         (key, offset))
            ranked.setdefault(ident, dict(row, passage=passage, offset=offset))
            boost = 1.4 if similarity >= thresholds.strong_min else 0.5
            weights[ident] = weights.get(ident, 0) + boost * similarity / (3 + rank)
            if first is not None:
                break
            first = offset
            if len(body) <= 3000:
                break
        if first is not None:
            rank += 1
    return [ranked[key] for key in sorted(weights, key=weights.get, reverse=True)[:limit]]


def index_home(home):
    from .store import Store
    with closing(Store(Path(home) / "engram.sqlite")) as store:
        stats = index_batch(store.path, vector_path(store), reconcile=True, retry=True,
                            limit=None, epoch=store.ai_epoch(), calibrate=True)
        print(f"{len(store.revisions())} revisions", stats)


if __name__ == "__main__":
    import sys
    index_home(sys.argv[1])
