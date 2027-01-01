"""Connect immutable sources, project cards and reviewed items to a rebuildable index."""
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote

from . import local_model, threads
from .search import fold, score
from .vectors import Document, VectorIndex, CHUNK_SIZE


def cards(library, *, item_ids=None):
    store = library.store
    for pid, p in (library.projects.items() if item_ids is None else ()):
        body = "\n".join(filter(None, (p["name"], ", ".join(p["aliases"]), p["description"])))
        if not threads.privileged(body) and store.ai_text(body):
            yield "p:" + pid, p["name"], pid, body
    for kid in library.items if item_ids is None else item_ids:
        item = library.items[kid]
        body = "\n".join(filter(None, (item["title"], ", ".join(item["tags"]))))
        if (library.safe_item(item) and not threads.privileged(body)
                and store.ai_text(body, evidence=item.get("evidence", ()))):
            yield "i:" + kid, item["title"], item["project_id"], body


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


def snapshot(library):
    store = library.store
    records = {"r:" + rid: doc for (rid,) in store.db.execute("SELECT id FROM revisions")
               if (doc := _revision_document(store, rid)).body}
    records.update({key: body for key, _, _, body in cards(library)})
    return records


def vector_path(store):
    return store.path.parent / "vectors.sqlite3"


def discard(store):
    path = vector_path(store)
    if path.exists():
        with closing(VectorIndex(path)) as index:
            index.clear()
            from . import contextual
            contextual.prune(store, index)


def _record_validator(library):
    catalog = {key: body for key, _, _, body in cards(library)}

    @lru_cache(maxsize=256)
    def permitted(key, checksum):
        doc = (_revision_document(library.store, key[2:]) if key.startswith("r:")
               else Document(catalog.get(key, "")))
        return bool(doc.body.strip()) and doc.digest() == checksum

    return permitted


def prune_excluded(store):
    """Discard affected vectors immediately and preserve eligible unchanged vectors."""
    from .library import Library

    path = vector_path(store)
    if path.exists():
        with closing(VectorIndex(path)) as index:
            index.prune(_record_validator(Library(store)))
            from . import contextual
            contextual.prune(store, index)


def synchronize(path, records, limit=32, retry=False):
    with closing(VectorIndex(path)) as index:
        if retry:
            index.retry_failed()
        return index.sync(records, limit=limit)


def index_batch(database, path, catalog, reconcile, retry=False, limit=48, epoch=None, *, cancelled=None,
                added_cards=(), calibrate=False, on_progress=None):
    """Resume from the sidecar queue without rereading the entire chat archive."""
    from .store import Store, digest

    with closing(Store.reader(database)) as store, closing(VectorIndex(path)) as index:
        epoch = store.ai_epoch() if epoch is None else epoch

        def current():
            return (not (cancelled and cancelled.is_set()) and store.ai_available()
                    and store.ai_epoch() == epoch)

        if not current():
            raise ValueError("Privacy settings changed during indexing")
        ungrounded = {key: value for key, value in catalog.items()
                      if threads.privileged(value) or not store.ai_text(value)}
        if ungrounded:
            from .library import Library
            grounded = {key: body for key, _, _, body in cards(Library(store))}
            catalog = {key: value for key, value in catalog.items()
                       if key not in ungrounded or grounded.get(key) == value}

        @lru_cache(maxsize=2)
        def load(key):
            if cancelled and cancelled.is_set():
                raise ValueError("Indexing was cancelled")
            if key.startswith("r:"):
                return _revision_document(store, key[2:])
            return Document(catalog.get(key, ""))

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
            digests.update({key: digest(body) for key, body in catalog.items()})
            if not current():
                raise ValueError("Privacy settings changed during indexing")
            index.reconcile(digests, load)
        elif added_cards and current():
            index.reconcile({k: digest(catalog[k]) for k in added_cards if k in catalog}, load, partial=True)
        with local_model.request_guard(current):
            stats = index.embed_pending(load, limit, guard=current, on_progress=on_progress)
            if calibrate and stats["pending"] == 0 and stats["indexed"] > 0 and current():
                index.calibrate(guard=current)
            return stats


def lookup(path, query, database=None, epoch=None):
    with closing(VectorIndex(path)) as index:
        if database is None:
            return index.search(query, limit=120, diverse=True)
        from .library import Library
        from .store import Store

        with closing(Store.reader(database)) as store:
            epoch = store.ai_epoch() if epoch is None else epoch

            def current():
                return store.ai_epoch() == epoch and store.ai_text(query)

            if not current():
                return []
            return index.search(query, limit=120, allowed=_record_validator(Library(store)), guard=current,
                                diverse=True)


def search_results(library, query, source="", since="", until="", project=None, semantic=(), limit=200,
                   *, thresholds=None):
    """Fuse lexical and cosine ranks. Never resolve hits outside the selected filters."""
    store = library.store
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
    ids = None
    if project:
        ids = {ev["revision_id"] for item in library.items.values() if item["project_id"] == project
               for ev in item["evidence"]}
        ids.update(r[0] for r in store.db.execute(
            "SELECT r.id FROM revisions r JOIN sources s ON s.id=r.source_id WHERE s.root=?",
            ("project:" + project,)))
    lexical = store.find(query, source=source, since=since, until=until, ids=ids, limit=limit)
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
    catalog = {}
    if not since and not until:
        for key, title, pid, body in cards(library):
            if project and pid != project:
                continue
            kind = "Project" if key.startswith("p:") else "Item"
            if source.casefold() not in (kind + " " + title).casefold():
                continue
            card = dict(id=key, card=True, project_id=pid, origin=kind, speaker=kind,
                        body=body, offset=0, passage=title, written="", uncertain=False)
            catalog[key] = card
            match = fold(query[1:-1]) in fold(body) if exact else score(query, body) > 0
            if match:
                ranked[key, 0] = card
                title_match = fold(query.strip('"')) in fold(title)
                # A card matching most words should outrank repeated hits for
                # just one word in a long reference document.
                coverage = score(query, body, semantic=False) / terms
                weights[key, 0] = 0.5 if title_match else 0.06 + 0.36 * coverage ** 2
    # Bilingual searches interleave their results. Preserve each record's
    # first rank, but take its best chunk across both languages.
    chunks = {}
    for key, offset, similarity in (semantic if not exact else ()):
        if similarity >= thresholds.search_min and offset >= 0:
            chunks.setdefault(key, []).append((offset, similarity))
    rank = 0
    for key, matches in chunks.items():
        if rank == 60:
            break
        matches.sort(key=lambda hit: hit[1], reverse=True)
        if key in catalog:
            row = catalog[key]
        elif key.startswith("r:"):
            rid = key[2:]
            if ids is not None and rid not in ids:
                continue
            found = store.db.execute("""SELECT r.*,s.path,s.root,s.deleted FROM revisions r
                                        JOIN sources s ON r.source_id=s.id WHERE r.id=?""", (rid,)).fetchone()
            if not found or (source.casefold() not in found["path"].casefold()
                             and source.casefold() not in unquote(found["origin"]).casefold()):
                continue
            if (since and found["written"][:10] < since) or (until and found["written"][:10] > until):
                continue
            row = dict(found, body=store.ai_body(rid))
        else:
            continue
        body = row["body"]
        first = None
        for offset, similarity in matches:
            if first is not None and abs(first - offset) < CHUNK_SIZE:
                continue
            if key in catalog:
                ident = key, 0
                ranked[ident] = row
            else:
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
            if key in catalog or len(body) <= 3000:
                break
        if first is not None:
            rank += 1
    return [ranked[key] for key in sorted(weights, key=weights.get, reverse=True)[:limit]]


def index_home(home):
    from .library import Library
    from .store import Store
    with closing(Store(Path(home) / "engram.sqlite")) as store:
        library = Library(store)
        catalog = {key: body for key, _, _, body in cards(library)}
        stats = index_batch(store.path, vector_path(store), catalog, reconcile=True, retry=True,
                            limit=None, epoch=store.ai_epoch(), calibrate=True)
        print(f"{len(library.projects)} projects, {len(store.revisions())} revisions", stats)


if __name__ == "__main__":
    import sys
    index_home(sys.argv[1])

def classification_context(library, query, source_id, *, corrections=True):
    """Return bounded candidates for the model to compare against the current thought."""
    from .library import item_version
    from .observations import profile

    store = library.store
    row = store.db.execute("SELECT root FROM sources WHERE id=?", (source_id,)).fetchone()
    root = row[0] if row else ""
    bound = root.removeprefix("project:") if root.startswith("project:") else None
    ranked_projects = []
    folded_query = fold(query)
    for project in library.projects.values():
        title, aliases, description = project["name"], project["aliases"], project["description"]
        fields = [title, *aliases, description]
        if not all(store.ai_text(value) for value in fields if value):
            continue
        import re
        exact = any(re.search(r"(?<!\w)" + re.escape(fold(name)) + r"(?!\w)", folded_query)
                    for name in (title, *aliases) if name)
        boost = 10 * (project["id"] == bound) + 5 * exact
        relevance = boost + max((score(query, field) for field in fields if field), default=0)
        ranked_projects.append((relevance, project))
    ranked_projects.sort(key=lambda pair: (-pair[0], pair[1]["name"].casefold()))
    project_ids = {p["id"] for relevance, p in ranked_projects[:3] if relevance > 0}
    if len(library.projects) <= 3:
        project_ids.update(p["id"] for _, p in ranked_projects)
    safe_relations = [r for r in library.relationships.values()
                      if r["type"] == "supersedes" and library.safe_relation(r)]
    retired = {r["target_id"] for r in safe_relations}
    ranked_items = []
    for item in library.items.values():
        if not library.safe_item(item):
            continue
        proofs = item["evidence"][-2:]
        text = " ".join([item["title"], *item.get("tags", ()), *(p["quote"] for p in proofs)])
        relevance = score(query, text)
        if not relevance and item["project_id"] not in project_ids:
            continue
        values = {k: item[k] for k in ("id", "title", "kind", "state", "project_id")}
        values.update(version=item_version(item), corrections=item.get("locked", []),
                      state="superseded" if item["id"] in retired else item["state"],
                      written=item.get("state_written") or (proofs[-1]["written"] if proofs else ""),
                      evidence=[dict(quote=e["quote"][:180], speaker=e.get("speaker", ""), written=e["written"])
                                for e in proofs])
        for key in ("assessment", "question", "scope"):
            if item.get(key):
                values[key] = item[key]
        ranked_items.append((relevance + (0.2 if item["project_id"] in project_ids else 0), values))
    ranked_items.sort(key=lambda pair: (pair[0], pair[1]["written"]), reverse=True)
    items = [item for _, item in ranked_items[:8]]
    projects = []
    for _, project in ranked_projects:
        pid = project["id"]
        if pid not in project_ids:
            continue
        recent = [dict(kind=i["kind"], state=i["state"], title=i["title"])
                  for i in items if i["project_id"] == pid][:3]
        observations = [dict(kind=r["kind"], quote=r["quote"][:140], written=r["written"],
                             historical=r["historical"]) for r in profile(library, pid)[:3]]
        projects.append(dict(id=pid, name=project["name"], aliases=project["aliases"][:6],
                             description=project["description"][:300], status=project["status"],
                             recent=recent, observations=observations))
    examples = correction_examples(library, query, project_ids) if corrections else []
    return projects, items, examples


def correction_examples(library, query, project_ids=(), limit=3):
    """Retrieve active, distinct examples from dated human edits."""
    examples, seen = [], set()
    for event in reversed(library.events):
        if event["actor"] != "user" or event["seq"] in library.disabled:
            continue
        for ident, item in event["data"].get("items", {}).items():
            current = library.items.get(ident)
            if not item or not current or not library.safe_item(item) or not library.safe_item(current):
                continue
            for field, edit in event["data"].get("correction", {}).items():
                if (ident, field) in seen or current.get(field) != edit["after"]:
                    continue
                seen.add((ident, field))
                proof = item["evidence"][-1] if item["evidence"] else None
                sample = proof["quote"][:240] if proof else item["title"]
                values = (sample, edit["before"], edit["after"])
                if not all(library.store.ai_text(value) for value in values if isinstance(value, str)):
                    continue
                if field == "project_id" and {v for v in values[1:] if v is not None} - set(project_ids):
                    continue
                relevance = score(query, sample + " " + item["title"])
                if relevance > 0:
                    examples.append((relevance, dict(quote=sample, field=field, before=edit["before"],
                                                     after=edit["after"], memory=ident)))
    selected = {}
    for _, example in sorted(examples, key=lambda pair: pair[0], reverse=True):
        key = (fold(example["quote"]), example["field"], str(example["after"]))
        selected.setdefault(key, example)
        if len(selected) == limit:
            break
    return list(selected.values())
