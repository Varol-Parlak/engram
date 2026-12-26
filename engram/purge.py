"""Deliberate source erasure across revisions, recorded snapshots and projections."""
import json
from pathlib import Path

from . import policy
from .intelligence import discard
from .search import fold
from .store import digest, now
from . import views


def _references(value, ids):
    if isinstance(value, dict):
        return value.get("revision_id") in ids or any(_references(v, ids) for v in value.values())
    if isinstance(value, list):
        return any(_references(v, ids) for v in value)
    return False


def _scrub(store, revisions):
    db = store.db
    ids = {r["id"] for r in revisions}
    events = [(seq, json.loads(encoded)) for seq, encoded in db.execute("SELECT seq,data FROM events")]
    proposals = {key for _, data in events for key, proposal in data.get("proposals", {}).items()
                 if _references(proposal, ids)}
    relationships = {key for _, data in events for key, link in data.get("relationships", {}).items()
                     if _references(link, ids)}
    invalidated = {}
    for seq, data in events:
        original = json.dumps(data)
        for group, keys in (("processed", ids), ("proposals", proposals), ("relationships", relationships)):
            if group in data:
                data[group] = {k: v for k, v in data[group].items() if k not in keys}
        if "rejected" in data:
            data["rejected"] = {k: v for k, v in data["rejected"].items() if v not in ids}
        effect = data.get("effect", {})
        removed_effect = _references(effect, ids) or effect.get("proposal_id") in proposals
        if removed_effect:
            data.pop("effect", None)
            data.pop("correction", None)
            if effect.get("item_id") and not effect.get("created"):
                invalidated.setdefault(effect["item_id"], {}).update({
                    field: (value, field in effect["before"], effect["before"].get(field))
                    for field, value in effect["after"].items()
                })
        for key, project in data.get("projects", {}).items():
            if project and project.get("description") and any(
                row["root"] == "project:" + key and project["description"] in row["body"] for row in revisions
            ):
                project["description"] = ""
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
            changes = invalidated.get(key, {})
            for field, (removed, had_before, before) in list(changes.items()):
                if field in data.get("correction", {}) or item.get(field) != removed:
                    del changes[field]
                elif had_before:
                    item[field] = before
                else:
                    item.pop(field, None)
            data.pop("correction", None)
            data.pop("effect", None)
            # A merged heading can be copied from a purged revision.
            title = fold(item["title"])
            copied = any(title in fold(r["body"]) for r in revisions)
            if copied and not any(title in fold(ev["quote"]) for ev in remaining):
                item["title"] = remaining[-1]["quote"][:150]
            item["keys"] = [fold(item["title"])]
        encoded = json.dumps(data)
        if encoded != original:
            db.execute("UPDATE events SET data=? WHERE seq=?", (encoded, seq))
            db.execute("DELETE FROM automation_reviews WHERE seq=?", (seq,))
    for source_id, root in {(r["source_id"], r["root"]) for r in revisions}:
        db.execute("DELETE FROM sources WHERE id=?", (source_id,))
        db.execute("DELETE FROM settings WHERE key IN (?,?,?)",
                   ("capture-pending:" + root, "capture-baseline:" + source_id, "chat-history:" + source_id))


def reconcile_erased_sources(store):
    """Reapply local source erasures to an older backup in the restore transaction."""
    ignored = {row[0] for row in store.db.execute("SELECT token FROM ignored")}
    if not ignored:
        return
    revisions = store.revisions()
    removed = {r["source_id"] for r in revisions for token in
               (digest(r["path"]), digest(r["origin"]), digest(r["root"] + r["digest"])) if token in ignored}
    if removed:
        _scrub(store, [r for r in revisions if r["source_id"] in removed])


def purge(library, source_id, folder: Path):
    store = library.store
    revisions = [r for r in store.revisions() if r["source_id"] == source_id]
    if not revisions:
        raise ValueError("This source is no longer available.")
    paths = {r[k] for r in revisions for k in ("origin", "path")}
    root = revisions[0]["root"]
    tokens = {digest(path) for path in paths} | {digest(root + r["digest"]) for r in revisions}
    # Clear verified generated pages first. A failed database transaction still
    # leaves all authoritative records available to rebuild the pages.
    if folder.exists():
        views.clear_generated(folder)
    with store.db as db:
        _scrub(store, revisions)
        db.executemany("INSERT OR IGNORE INTO ignored VALUES(?,?)", [(root, token) for token in tokens])
        store.invalidate_ai()
        db.execute("INSERT INTO events(at,actor,action,data) VALUES(?,?,?,?)",
                   (now(), "system", "Purge", "{}"))
    discard(store)
    library.rebuild()
    for action in policy.ACTIONS:
        policy.stats(library, action)
    store.invalidate_index()
    store.db.execute("VACUUM")
    views.generate_library(folder, library)
