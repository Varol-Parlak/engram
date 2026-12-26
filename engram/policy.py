"""Automatic filing of supported claims and separate permissions for state changes."""
from contextlib import nullcontext
import re

from .search import fold

ACTIONS = {
    "memory_create": "Create unfiled ideas, notes and problems",
    "memory_update": "Update memories",
    "memory_close": "Complete tasks",
    "memory_reopen": "Reopen tasks",
    "memory_attach": "Attach evidence",
    "memory_replace_decision": "Replace scoped decisions",
}
_REVIEW_ACTIONS = ("Accept", "Accept edit", "Dismiss")


def organizing(library):
    row = library.store.db.execute("SELECT enabled FROM automation WHERE action='organize'").fetchone()
    return bool(row and row[0])


def set_organizing(library, enabled):
    """The automation table is deliberately reset by restore. Include the existing inbox."""
    db = library.store.db
    try:
        with db:
            db.execute("INSERT OR REPLACE INTO automation VALUES ('organize', ?)", (int(enabled),))
            return run(library) if enabled else 0
    except Exception:
        library.rebuild()
        raise


def optional_report(p):
    """Assistant-only speculation with no proposed change can stay in the archive."""
    return (p.get("speaker") == "assistant" and p.get("action") in ("create", "review")
            and not (p.get("target_id") or p.get("relations") or p.get("review_only"))
            and all(e["speaker"] == "assistant" and e["role"] != "contradiction"
                    for e in p.get("evidence", ())))


def _explicit_project(library, p):
    # The model tends to pick a project even for unrelated conversations.
    if not p["project_id"]:
        return None
    text = fold(p["quote"])
    matches = {pid for pid, project in library.projects.items()
               if project["status"] == "active" and any(
                   re.search(r"(?<!\w)" + re.escape(fold(name)) + r"(?!\w)", text)
                   for name in [project["name"], *project["aliases"]] if len(name) >= 2)}
    return p["project_id"] if matches == {p["project_id"]} else None


def filing_plan(library, p):
    """Return a grounded create or evidence attachment. Never rewrite an existing claim."""
    if (not p.get("prompt_version") or p.get("action") not in ("create", "attach", "update")
            or p.get("review_only") or p.get("citation_recovered") or p.get("uncertainty")
            or p.get("reason") or p.get("assessment") or p.get("relations")
            or p.get("reported_speaker") or not p.get("evidence")
            or not library.store.ai_available() or not library.safe_item(p)):
        return None
    for e in p["evidence"]:
        if (e["role"] == "contradiction"
                or not library.store.db.execute("""
                    SELECT 1 FROM revisions r JOIN sources s ON s.id=r.source_id
                    WHERE r.id=? AND NOT s.deleted AND r.rowid=(
                        SELECT MAX(rowid) FROM revisions WHERE source_id=s.id)
                    """, (e["revision_id"],)).fetchone()):
            return None
    if p["speaker"] == "assistant":
        if (p["strength"] != "reported" or p["kind"] not in {"idea", "note", "solution", "fact", "problem"}
                or p["state"] in {"verified", "done"}):
            return None
    elif p["speaker"] != "user" or p["strength"] not in {"direct", "verified"}:
        return None

    if p["action"] != "create":
        item = library.items.get(p["target_id"])
        if (not item or not library.safe_item(item) or item.get("speaker") != p["speaker"]
                or any(item[k] != p[k] for k in ("title", "kind", "state", "project_id"))
                or any(item.get(k) != p.get(k) for k in ("scope", "question"))):
            return None
        return "attach", item["id"], item["project_id"]

    if (p["title"] not in p["quote"] or p.get("target_id") or p["state"] in
            {"cancelled", "postponed", "superseded"}):
        return None
    if p["state"] in ("verified", "done") and p["role"] != "verification":
        return None
    if p["kind"] in ("task", "goal", "decision", "preference", "constraint"):
        if (p["uncertain"] or p["role"] not in ("statement", "adoption", "verification")
                or p["quote"].rstrip().endswith("?") or p["kind"] == "decision" and p["role"] != "adoption"):
            return None
    project = _explicit_project(library, p)
    title = " ".join(p["title"].casefold().split())
    matches = []
    for item in library.items.values():
        if item["project_id"] != project or item["kind"] != p["kind"]:
            continue
        if " ".join(item["title"].casefold().split()) == title:
            matches.append(item)
        elif p["kind"] == "decision" and any(p.get(k) and p[k] == item.get(k) for k in ("scope", "question")):
            return None
    if not matches:
        return "create", None, project
    if len(matches) == 1:
        item = matches[0]
        if (item.get("speaker") == p["speaker"] and item["state"] == p["state"]
                and all(item.get(k) == p.get(k) for k in ("scope", "question"))
                and any(e["quote"].casefold().strip() == p["quote"].casefold().strip()
                        for e in item["evidence"]) and library.safe_item(item)):
            return "attach", item["id"], project
    return None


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
    organize = organizing(library)
    if not organize and not any(stats(library, action)["enabled"] for action in ACTIONS):
        return 0
    count = 0
    pending = library.proposals if proposal_ids is None else proposal_ids
    for proposal_id in list(pending):
        try:
            library.accept(proposal_id, automatic=True)
        except ValueError:
            continue
        count += 1
    return count
