"""Opt-in automation permissions earned through active model proposal reviews."""
from contextlib import nullcontext

ACTIONS = {
    "memory_create": "Create unfiled ideas, notes and problems",
    "memory_update": "Update memories",
    "memory_close": "Complete tasks",
    "memory_reopen": "Reopen tasks",
    "memory_attach": "Attach evidence",
    "memory_replace_decision": "Replace scoped decisions",
}
_REVIEW_ACTIONS = ("Accept", "Accept edit", "Dismiss")


def classify(library, proposal, *, for_review=False):
    """Determine the permission category using validated structured fields."""
    p = proposal
    action = p.get("action")
    if (not p.get("prompt_version") or action not in ("create", "update", "attach", "link")
            or p.get("uncertainty") or p.get("citation_recovered") or p.get("strength") == "inferred"
            or not p.get("evidence") or any(not library.eligible_proof(e) for e in p["evidence"])):
        return None
    if not for_review:
        latest = library.store.db.execute("""
            SELECT s.deleted, r.rowid = (SELECT MAX(rowid) FROM revisions WHERE source_id=s.id) AS current
            FROM revisions r JOIN sources s ON s.id=r.source_id WHERE r.id=?
        """, (p["revision_id"],)).fetchone()
        if (p.get("review_only") or p.get("uncertain") and action in ("update", "link")
                or latest is None or latest["deleted"] or not latest["current"]):
            return None
    item = library.items.get(p.get("target_id"))
    replacement = any(r["type"] == "supersedes" for r in p.get("relations", ()))
    # The v5 held-out run assigned all 30 standalone claims to projects.
    # A good history on unfiled notes must never unlock project routing.
    if action == "create" and not replacement and (
            p["kind"] not in {"idea", "note", "problem"} or p["project_id"] or p.get("relations")):
        return None
    if action == "link":
        return None
    if action != "create":
        if not item or not library.safe_item(item) or library._older(item, p) and action != "attach":
            return None
        if action == "update":
            if (item["kind"] != p["kind"] or item["project_id"] != p["project_id"] or item["title"] != p["title"]
                    or any(item[k] != p[k] for k in item.get("locked", ()) if k in p)):
                return None
            if p["kind"] == "decision":
                return None
            if p["kind"] == "task":
                if p["state"] in ("cancelled", "postponed") and item["state"] != p["state"]:
                    return None
                if p["state"] == "done" and item["state"] != "done":
                    return "memory_close" if p["strength"] == "verified" else None
                if p["state"] == "open" and item["state"] == "done":
                    return "memory_reopen" if p["strength"] in ("verified", "direct") else None
            if p["state"] != item["state"]:
                return None
    if any(r["type"] == "supersedes" for r in p.get("relations", ())):
        if (p.get("uncertain") or not p.get("scope") or p["speaker"] != "user"
                or p["kind"] != "decision" or p["state"] != "decided"
                or not any(e["role"] == "adoption" and e["speaker"] == "user" for e in p["evidence"])
                or not for_review and any(library.dependent_tasks(r["target_id"])
                                          for r in p["relations"] if r["type"] == "supersedes")):
            return None
        return "memory_replace_decision"
    return "memory_" + action


def _check_action(action):
    if action not in ACTIONS:
        raise ValueError("Unknown automation action.")


def record(library, seq, action, correct):
    """Save one human review against its event sequence."""
    _check_action(action)
    with library.store.db as db:
        db.execute("""
            INSERT OR IGNORE INTO automation_reviews (seq, action, correct)
            SELECT seq, ?, ? FROM events
            WHERE seq = ? AND actor = 'user' AND action IN (?, ?, ?)
        """, (action, int(bool(correct)), seq, *_REVIEW_ACTIONS))
    stats(library, action)


def stats(library, action):
    """Count active reviews and remove permission if its requirements are no longer met."""
    _check_action(action)
    db = library.store.db
    active = [
        bool(row["correct"]) for row in db.execute("""
            SELECT r.seq, r.correct FROM automation_reviews r JOIN events e ON e.seq = r.seq
            WHERE r.action = ? AND e.actor = 'user' AND e.action IN (?, ?, ?)
        """, (action, *_REVIEW_ACTIONS)) if row["seq"] not in library.disabled
    ]
    reviewed = len(active)
    wrong = reviewed - sum(active)
    eligible = reviewed >= 100 and wrong <= 2
    row = db.execute("SELECT enabled FROM automation WHERE action = ?", (action,)).fetchone()
    enabled = bool(row and row["enabled"])
    if enabled and not eligible:
        enable(library, action, False)
        enabled = False
    return dict(reviewed=reviewed, wrong=wrong, eligible=eligible, enabled=enabled)


def enable(library, action, enabled):
    _check_action(action)
    if enabled and not stats(library, action)["eligible"]:
        raise ValueError("Automation requires at least 100 reviews with no more than two wrong.")
    db = library.store.db
    with nullcontext(db) if db.in_transaction else db:
        db.execute("""
            INSERT INTO automation(action, enabled) VALUES (?, ?)
            ON CONFLICT(action) DO UPDATE SET enabled = excluded.enabled
        """, (action, int(bool(enabled))))


def run(library, proposal_ids=None):
    """Apply eligible pending proposals using the normal acceptance and undo path."""
    enabled = {action for action in ACTIONS if stats(library, action)["enabled"]}
    if not enabled:
        return 0
    count = 0
    pending = library.proposals if proposal_ids is None else proposal_ids
    for proposal_id in list(pending):
        proposal = library.proposals[proposal_id]
        if classify(library, proposal) in enabled:
            try:
                library.accept(proposal_id, automatic=True)
            except ValueError:
                continue
            count += 1
    return count
