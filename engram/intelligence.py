"""Connect immutable sources, project cards and reviewed items to a rebuildable index."""
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote

from . import local_model
from .search import fold, score
from .vectors import VectorIndex, CHUNK_SIZE


def cards(library):
    for pid, p in library.projects.items():
        body = "\n".join(filter(None, (p["name"], ", ".join(p["aliases"]), p["description"])))
        yield "p:" + pid, p["name"], pid, body
    for kid, item in library.items.items():
        body = "\n".join(filter(None, (item["title"], ", ".join(item["tags"]))))
        yield "i:" + kid, item["title"], item["project_id"], body


def snapshot(library):
    records = {"r:" + rid: body for rid, body in library.store.db.execute("SELECT id,body FROM revisions")}
    records.update({key: body for key, _, _, body in cards(library)})
    return records


def vector_path(store):
    return store.path.parent / "vectors.sqlite3"


def discard(store):
    path = vector_path(store)
    if path.exists():
        with closing(VectorIndex(path)) as index:
            index.clear()


def synchronize(path, records, limit=32, retry=False):
    with closing(VectorIndex(path)) as index:
        if retry:
            index.retry_failed()
        return index.sync(records, limit=limit)


def index_batch(database, path, catalog, reconcile, retry=False, limit=48):
    """Resume from the sidecar queue without rereading the entire chat archive."""
    from .store import Store, digest

    with closing(Store.reader(database)) as store, closing(VectorIndex(path)) as index:
        @lru_cache(maxsize=2)
        def load(key):
            if key in catalog:
                return catalog[key]
            row = store.db.execute("SELECT body FROM revisions WHERE id=?", (key[2:],)).fetchone()
            if row is None:
                raise ValueError("Library changed during indexing")
            return row[0]

        if retry:
            index.retry_failed()
        if reconcile:
            digests = {"r:" + rid: checksum for rid, checksum in store.db.execute("SELECT id,digest FROM revisions")}
            digests.update({key: digest(body) for key, body in catalog.items()})
            index.reconcile(digests, load)
        return index.embed_pending(load, limit)


def lookup(path, query):
    with closing(VectorIndex(path)) as index:
        return index.search(query, limit=100)


def search_results(library, query, source="", since="", until="", project=None, semantic=(), limit=200):
    """Fuse lexical and cosine ranks. Never resolve hits outside the selected filters."""
    store = library.store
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
    for rank, row in enumerate(lexical):
        ident = ("r:" + row["id"], row["offset"])
        ranked[ident] = row
        repeated = occurrences.get(row["id"], 0)
        weights[ident] = 1.0 / ((3 + rank) * (1 + repeated))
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
                coverage = score(query, body, semantic=False) / max(1, score(query, query, semantic=False))
                weights[key, 0] = 0.5 if title_match else 0.06 + 0.36 * coverage ** 2
    seen = set()
    for rank, (key, offset, similarity) in enumerate(semantic if not exact else ()):
        if similarity < 0.45 or key in seen or rank >= 25:
            continue
        seen.add(key)
        if key in catalog:
            ident = key, 0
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
            passage = found["body"][offset:offset + CHUNK_SIZE]
            if not passage.strip():
                continue
            ident = next((i for i in ranked if i[0] == key and offset <= i[1] < offset + len(passage)),
                         (key, offset))
            row = dict(found, passage=passage, offset=offset)
        else:
            continue
        ranked.setdefault(ident, row)
        # A generic translated keyword can be much more predictive than a
        # vaguely related vector. Reward agreement without burying literal hits.
        weights[ident] = weights.get(ident, 0) + 0.40 * similarity / (3 + rank)
    return [ranked[key] for key in sorted(weights, key=weights.get, reverse=True)[:limit]]


def suggest_record(body, projects):
    """Prefer explicitly named projects and keep the model context bounded."""
    folded = fold(body)
    by_relevance = sorted(projects, key=lambda p: any(
        fold(n) in folded for n in [p["name"], *p["aliases"]] if n), reverse=True)
    return local_model.suggest(body, by_relevance[:32])


def index_home(home):
    from .library import Library
    from .store import Store
    with closing(Store(Path(home) / "engram.sqlite")) as store:
        library = Library(store)
        stats = synchronize(vector_path(store), snapshot(library), limit=None, retry=True)
        print(f"{len(library.projects)} projects, {len(store.revisions())} revisions", stats)


if __name__ == "__main__":
    import sys
    index_home(sys.argv[1])
