"""Opt-in review policy for adding ideas and notes."""
from pathlib import PureWindowsPath
import re

from .interpret import (
    _ATTRIBUTED, _CONDITIONAL, _DECIDED, _DONE, _NEGATIVE, _OPEN, _POSTPONED,
    _QUOTED, _normalize, _passages, propose,
)
from .search import fold

ACTIONS = {"add_idea": "Add ideas", "add_note": "Add notes"}
_REVIEW_ACTIONS = ("Accept", "Accept edit", "Dismiss")
_LABELS = {"idea": "add_idea", "fikir": "add_idea", "note": "add_note", "not": "add_note"}
_LABEL = re.compile(r"^(idea|fikir|note|not)\s*:\s+\S")
_CONFLICT = re.compile(r"\bconflict(?:ed)?\b|<<<<<<<|>>>>>>>")
_UNTRUSTED = re.compile(
    r"(?m)^\s*(?:>\s*|\x60{3,}|~{3,}|(?:[-*+]\s+)?\**"
    r"(?:assistant|asistan|chatgpt|gemini|ai|system|developer)\**\s*:)"
    r"|https?://|\b(?:prompt injection|system prompt|(?:ignore|disregard|override)\s+"
    r"(?:all |the |any )?(?:previous |prior |above )?instructions|"
    r"enable automation|bypass review)\b"
)
_UNSAFE_INTENT = (_ATTRIBUTED, _CONDITIONAL, _DECIDED, _DONE, _NEGATIVE, _OPEN, _POSTPONED)


def classify(library, p):
    """Return the action for a live, safely additive proposal, if any."""
    if p.get("engine", "rules-v1") != "rules-v1":
        return None
    quote = p["quote"]
    normalized = _normalize(quote)
    label = _LABEL.match(normalized)
    if not label or _QUOTED.search(quote) or any(regex.search(normalized) for regex in _UNSAFE_INTENT):
        return None
    action = _LABELS[label[1]]
    expected = ("idea", "suggested") if action == "add_idea" else ("note", "mentioned")
    if (p["kind"], p["state"]) != expected or p.get("target_id"):
        return None
    row = library.store.db.execute("""
        SELECT r.origin, r.speaker, r.warning, r.body, s.path, s.deleted,
               r.rowid = (SELECT MAX(rowid) FROM revisions WHERE source_id = s.id) AS latest
        FROM revisions r JOIN sources s ON r.source_id = s.id WHERE r.id = ?
    """, (p["revision_id"],)).fetchone()
    if not row or row["speaker"] != "user" or row["warning"] or row["deleted"] or not row["latest"]:
        return None
    if (PureWindowsPath(row["origin"]).suffix.lower() not in {".md", ".markdown", ".txt"}
            or "://" in row["origin"] or _CONFLICT.search(row["path"].casefold())
            or _CONFLICT.search(row["origin"].casefold())):
        return None
    body = _normalize(row["body"])
    if _UNTRUSTED.search(body) or _CONFLICT.search(body) or quote not in _passages(row["body"]):
        return None

    projects = list(library.projects.values())
    destinations = {
        project["id"] for project in projects
        for name in (project["name"], *project["aliases"])
        if name.strip() and re.search(rf"(?<!\w){re.escape(_normalize(name.strip()))}(?!\w)", normalized)
    }
    if len(destinations) > 1:
        return None
    if p["project_id"] is not None and (
        p["project_id"] not in destinations or library.projects[p["project_id"]]["status"] != "active"
    ):
        return None
    derived = propose(quote, projects)
    if len(derived) != 1 or any(p[field] != value for field, value in derived[0].items()):
        return None

    title = fold(p["title"])
    if any(title == fold(item["title"]) or title in item["keys"] for item in library.items.values()):
        return None
    if any(other != p["id"] and title == fold(q["title"]) for other, q in library.proposals.items()):
        return None
    if any(event["seq"] in library.disabled and event["actor"] == "automation"
           and p["id"] in event["data"].get("proposals", {}) for event in library.events):
        return None
    return action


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
    with library.store.db as db:
        db.execute("""
            INSERT INTO automation(action, enabled) VALUES (?, ?)
            ON CONFLICT(action) DO UPDATE SET enabled = excluded.enabled
        """, (action, int(bool(enabled))))


def run(library):
    """Apply eligible pending proposals using the normal acceptance and undo path."""
    enabled = {action for action in ACTIONS if stats(library, action)["enabled"]}
    if not enabled:
        return 0
    count = 0
    for proposal_id, proposal in list(library.proposals.items()):
        if classify(library, proposal) in enabled:
            library.accept(proposal_id, automatic=True)
            count += 1
    return count

