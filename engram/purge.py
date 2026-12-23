"""Deliberate source erasure across revisions, recorded snapshots and projections."""
import json
from pathlib import Path

from . import policy
from .intelligence import discard
from .search import fold
from .store import digest, now
from .views import clear_generated, generate


def purge(library, source_id, folder: Path):
    store = library.store
    revisions = [r for r in store.revisions() if r["source_id"] == source_id]
    if not revisions:
        raise ValueError("This source is no longer available.")
    ids = {r["id"] for r in revisions}
    proposals = {k for e in library.events for k, p in e["data"].get("proposals", {}).items()
                 if p and p["revision_id"] in ids}
    paths = {r[k] for r in revisions for k in ("origin", "path")}
    root = revisions[0]["root"]
    tokens = {digest(path) for path in paths} | {digest(root + r["digest"]) for r in revisions}
    # Clear verified generated pages first. A failed database transaction still
    # leaves all authoritative records available to rebuild the pages.
    if folder.exists():
        clear_generated(folder)
    discard(store)
    with store.db as db:
        for event in library.events:
            data = json.loads(json.dumps(event["data"]))
            for group, keys in (("processed", ids), ("proposals", proposals)):
                if group in data:
                    data[group] = {k: v for k, v in data[group].items() if k not in keys}
            if "rejected" in data:
                data["rejected"] = {k: v for k, v in data["rejected"].items() if v not in ids}
            for key, item in data.get("items", {}).items():
                if not item:
                    continue
                remaining = [ev for ev in item["evidence"] if ev["revision_id"] not in ids]
                if len(remaining) == len(item["evidence"]):
                    continue
                if not remaining:
                    data["items"][key] = None
                    continue
                item["evidence"] = remaining
                # A merged item's heading or match keys can be copied verbatim
                # from the purged note. Derive a fresh label from surviving text.
                title = fold(item["title"])
                copied_from_removed = any(title in fold(r["body"]) for r in revisions)
                if copied_from_removed and not any(title in fold(ev["quote"]) for ev in remaining):
                    item["title"] = remaining[-1]["quote"][:150]
                item["keys"] = [fold(item["title"])]
            if data != event["data"]:
                db.execute("UPDATE events SET data=? WHERE seq=?", (json.dumps(data), event["seq"]))
                if db.execute("PRAGMA user_version").fetchone()[0] >= 2:
                    db.execute("DELETE FROM automation_reviews WHERE seq=?", (event["seq"],))
        db.execute("DELETE FROM sources WHERE id=?", (source_id,))
        db.execute("DELETE FROM settings WHERE key IN (?,?)",
                   ("capture-pending:" + root, "capture-baseline:" + source_id))
        db.executemany("INSERT OR IGNORE INTO ignored VALUES(?,?)", [(root, token) for token in tokens])
        db.execute("INSERT INTO events(at,actor,action,data) VALUES(?,?,?,?)",
                   (now(), "system", "Purge", "{}"))
    library.rebuild()
    for action in policy.ACTIONS:
        policy.stats(library, action)
    store.rebuild()
    store.db.execute("VACUUM")
    generate(folder, library.projects, library.items)
