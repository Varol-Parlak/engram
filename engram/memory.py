"""Derived comparisons of user passages and reviewed items. No automatic merges."""
from contextlib import closing
from collections import defaultdict
import re

from .intelligence import vector_path
from .interpret import _passages, propose
from .library import Library
from .pairs import candidate_pairs
from .patterns import classify
from .search import fold
from .store import Store, digest, sensitive, uid
from .threads import thread_label


def facts(library):
    items = library.items
    connections = defaultdict(list)
    result = []
    dates = {}
    for event in library.events:
        if event["seq"] not in library.disabled:
            for key in event["data"].get("items", {}):
                dates[key] = event["at"]
    for key, item in items.items():
        for proof in item["evidence"]:
            connections[proof["revision_id"]].append((proof["quote"], item))
        if not sensitive(item["title"]):
            result.append(dict(key="i:" + key, vector_key="i:" + key, offset=0, item_id=key,
                               label="Reviewed item", text=item["title"], revision_id=None,
                               kind=item["kind"], state=item["state"], project_id=item["project_id"],
                               written=max((ev["written"] for ev in item["evidence"]), default=dates.get(key, ""))))
    projects = list(library.projects.values())
    names = [(p["id"], re.compile(r"(?<!\w)" + re.escape(fold(name)) + r"(?!\w)"))
             for p in projects for name in [p["name"], *p["aliases"]] if name.strip()]
    for row in library.store.db.execute("""SELECT id,origin,body,written FROM revisions
                                         WHERE speaker='user' AND warning=0 ORDER BY rowid"""):
        rid = row["id"]
        start = 0
        for text in _passages(row["body"]):
            offset = row["body"].find(text, start)
            if offset < 0:
                continue
            start = offset + len(text)
            if not 6 <= len(text) <= 1200 or digest(text.strip()) in library.rejected:
                continue
            owners = {i["id"]: i for quote, i in connections.get(rid, ()) if text in quote}
            item = next(iter(owners.values())) if len(owners) == 1 else None
            hint = next(iter(propose(text, [])), {})
            normalized = fold(text)
            matches = {pid for pid, name in names if name.search(normalized)}
            pid = item["project_id"] if item else (next(iter(matches)) if len(matches) == 1 else None)
            result.append(dict(key=f"r:{rid}:{offset}", vector_key="r:" + rid, offset=offset, revision_id=rid,
                               label=thread_label(row["origin"]), text=text, item_id=item["id"] if item else None,
                               ambiguous=len(owners) > 1,
                               kind=hint.get("kind", "note"), state=hint.get("state", "mentioned"),
                               written=row["written"], project_id=pid))
    result.sort(key=lambda row: row["written"])
    return result


def analyze(database):
    with closing(Store.reader(database)) as store:
        store.db.execute("BEGIN")
        rows = facts(Library(store))
        ignored = set(store.get("hidden_comparisons", []))
        path = vector_path(store)
    matches = []
    for i, j, cosine in candidate_pairs(rows, path):
        a, b = rows[i], rows[j]
        if a["revision_id"] and a["revision_id"] == b["revision_id"]:
            continue
        if a["item_id"] and a["item_id"] == b["item_id"] and not (a["revision_id"] and b["revision_id"]):
            continue
        match = classify(a, b, cosine)
        if not match:
            continue
        kind, reason = match
        if kind == "repeat" and a["item_id"] and a["item_id"] == b["item_id"]:
            continue
        fingerprint = digest(repr((kind, sorted((r["key"], r["text"], r["state"]) for r in (a, b)))))
        if fingerprint not in ignored:
            matches.append(dict(id=fingerprint, kind=kind, reason=reason, left=a, right=b))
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
        proof = library._evidence(row["revision_id"], row["text"])
        if proof not in item["evidence"]:
            item["evidence"].append(proof)
    item["evidence"].sort(key=lambda ev: ev["written"])
    library._validate(item)
    pending = {k: None for k, p in library.proposals.items()
               if any((r["revision_id"], r["text"]) == (p["revision_id"], p["quote"]) for r in (a, b))}
    library._record("Combine evidence", items={item["id"]: item}, proposals=pending)
    return item["id"]
