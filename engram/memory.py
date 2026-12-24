"""Derived comparisons of user passages and reviewed items. No automatic merges."""
from contextlib import closing
from collections import defaultdict

from .interpret import _passages
from .library import Library
from .search import fold
from .store import Store, digest, uid
from .threads import thread_label


def facts(library):
    """Collect reviewed items and eligible literal excerpts for Connections."""
    connections = defaultdict(list)
    result = []
    dates = {}
    for event in library.events:
        if event["seq"] not in library.disabled:
            for key in event["data"].get("items", {}):
                dates[key] = event["at"]
    for key, item in library.items.items():
        if not library.safe_item(item):
            continue
        for proof in item["evidence"]:
            connections[proof["revision_id"]].append((proof, item))
        result.append(dict(key="i:" + key, vector_key="i:" + key, offset=0, item_id=key,
                           label="Reviewed item", text=item["title"], revision_id=None,
                           kind=item["kind"], state=item["state"], project_id=item["project_id"],
                           written=max((ev["written"] for ev in item["evidence"]), default=dates.get(key, ""))))
    for row in library.store.db.execute("""SELECT id,origin,written FROM revisions
                                         WHERE speaker='user' AND warning=0 ORDER BY rowid"""):
        rid = row["id"]
        for start, segment in library.store.ai_segments(rid):
            cursor = 0
            for text in _passages(segment):
                pos = segment.index(text, cursor)
                cursor = pos + len(text)
                if not 6 <= len(text) <= 1200:
                    continue
                owners = {i["id"]: i for e, i in connections.get(rid, ())
                          if text == e["quote"] or e.get("start", -1) == start + pos}
                item = next(iter(owners.values())) if len(owners) == 1 else None
                offset = start + pos
                result.append(dict(key=f"r:{rid}:{offset}", vector_key="r:" + rid, offset=offset,
                                   revision_id=rid, label=thread_label(row["origin"]), text=text,
                                   item_id=item["id"] if item else None, ambiguous=len(owners) > 1,
                                   kind=item["kind"] if item else "note", state=item["state"] if item else "mentioned",
                                   written=row["written"], project_id=item["project_id"] if item else None))
    return sorted(result, key=lambda row: (row["written"], row["key"]))


def analyze(database):
    """Show established links and repeated literal text from independent sources."""
    with closing(Store.reader(database)) as store:
        store.db.execute("BEGIN")
        library = Library(store)
        rows = facts(library)
        ignored = set(store.get("hidden_comparisons", []))
        graph = list(r for r in library.relationships.values() if library.safe_relation(r))
    matches = []
    reviewed = {r["item_id"]: r for r in rows if r["revision_id"] is None}
    for link in graph:
        left, right = reviewed.get(link["source_id"]), reviewed.get(link["target_id"])
        if not left or not right or link["id"] in ignored:
            continue
        left, right = sorted((left, right), key=lambda row: row["written"])
        kind = "conflict" if link["type"] == "supersedes" else "connection"
        matches.append(dict(id=link["id"], kind=kind, left=left, right=right, relationship=link["type"],
                            reason="Recorded relationship: " + link["type"].replace("_", " ")))

    literal = defaultdict(list)
    for row in rows:
        text = fold(row["text"])
        for older in literal[text][-4:]:
            if (older["revision_id"] == row["revision_id"] or row["item_id"]
                    and row["item_id"] == older["item_id"]):
                continue
            if older["project_id"] and row["project_id"] and older["project_id"] != row["project_id"]:
                continue
            key = digest(repr(("repeat", older["key"], row["key"], text)))
            if key not in ignored:
                matches.append(dict(id=key, kind="repeat", left=older, right=row,
                                    reason="The two records contain the same wording."))
        literal[text].append(row)
    return sorted(matches, key=lambda m: m["right"]["written"], reverse=True)

def hide(library, finding):
    previous = set(library.store.get("hidden_comparisons", []))
    library.store.set("hidden_comparisons", sorted(previous | {finding["id"]}))


def can_combine(finding):
    if not finding or finding["kind"] != "repeat":
        return False
    a, b = finding["left"], finding["right"]
    if a.get("ambiguous") or b.get("ambiguous"):
        return False
    if a.get("item_id") and b.get("item_id"):
        return a["item_id"] != b["item_id"]
    if a.get("item_id") or b.get("item_id"):
        return bool((b if a.get("item_id") else a).get("revision_id"))
    return bool(a.get("revision_id") and b.get("revision_id") and a["revision_id"] != b["revision_id"])


def combine(library, finding):
    """Explicit confirmation is handled by the view. Preserve the earlier item's corrections."""
    a, b = finding["left"], finding["right"]
    if not can_combine(finding):
        raise ValueError("Select a repeat with two unambiguous sources.")
    if any(r["item_id"] and r["item_id"] not in library.items for r in (a, b)):
        raise ValueError("These items changed. Refresh connections.")
    if a["item_id"] and b["item_id"] and a["item_id"] != b["item_id"]:
        return library.merge(a["item_id"], b["item_id"])
    existing = library.items.get(a["item_id"] or b["item_id"])
    if existing:
        item = dict(existing, evidence=list(existing["evidence"]))
    else:
        title = a["text"][:150]
        item = dict(id=uid(), title=title, kind="idea", state="suggested", tags=[], evidence=[],
                    project_id=None, origins=[], corrected=True, locked=["title", "kind", "state", "project_id"],
                    keys=[fold(title)])
    for row in (a, b):
        if not row["revision_id"] or row["item_id"]:
            continue
        proof = library._evidence(row["revision_id"], row["text"], start=row["offset"])
        if not library.eligible_proof(proof):
            raise ValueError("This passage is no longer available. Refresh Connections.")
        if proof not in item["evidence"]:
            item["evidence"].append(proof)
    item["evidence"].sort(key=lambda ev: ev["written"])
    library._validate(item)
    pending = {k: None for k, p in library.proposals.items()
               if any((r["revision_id"], r["text"]) == (p["revision_id"], p["quote"]) for r in (a, b))}
    library._record("Combine evidence", items={item["id"]: item}, proposals=pending)
    return item["id"]
