"""Read-only project activity from saved references and library history."""
from datetime import date, datetime, timedelta, timezone
from itertools import chain

from . import observations
from .library import FIELDS
from .store import sensitive


_PREVIEW_LIMIT = 240


def _timestamp(value):
    stamp = datetime.fromisoformat(value)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _preview(text):
    if sensitive(text):
        return ""
    line = " ".join(text.split(maxsplit=_PREVIEW_LIMIT))
    return line if len(line) <= _PREVIEW_LIMIT else line[:_PREVIEW_LIMIT - 1].rstrip() + "…"


def _entry(label, written, text, kind, *, revision_id=None, item_id=None, quote=None):
    return dict(label=label, written=written, text=text, kind=kind,
                revision_id=revision_id, item_id=item_id, quote=quote)


def _history(library, pid, item_ids):
    previous, first, changed, events = {}, {}, {}, []
    for event in library.events:
        if event["seq"] in library.disabled:
            continue
        changes, at, action = event["data"], event["at"], event["action"]
        project = changes.get("projects", {}).get(pid)
        if project:
            events.append((action, at, project["name"], None))
        for key, item in changes.get("items", {}).items():
            old = previous.get(key)
            previous[key] = item
            if key in item_ids and item:
                first.setdefault(key, at)
                if old and any(item.get(field) != old.get(field) for field in FIELDS):
                    if action in {"Edit item", "Accept edit"}:
                        changed[key] = at
            if item and item["project_id"] == pid:
                events.append((action, at, item["title"], item))
            elif old and old["project_id"] == pid and item:
                events.append(("Moved item", at, old["title"], old))
    return first, changed, events


def overview(library, pid, *, today=None) -> dict:
    """Return a factual project brief, dated timeline, and inactive open work."""
    project = library.projects.get(pid)
    if not project:
        return dict(summary="Project unavailable.", entries=[], stale=[])

    if isinstance(today, datetime):
        today = today.date()
    cutoff = (today or date.today()) - timedelta(days=30)
    items = {key: item for key, item in library.items.items()
             if item["project_id"] == pid and library.safe_item(item)}
    retired = {r["target_id"] for r in library.relationships.values()
               if r["type"] == "supersedes" and library.safe_relation(r)}
    entries = []
    for ref in observations.history(library, pid):
        label = ref["label"] + (" · Historical" if ref["historical"] else "")
        entries.append(dict(_entry(label, ref["written"], _preview(ref["quote"]), ref["kind"],
                                   revision_id=ref["revision_id"], quote=ref["quote"]),
                            historical=ref["historical"]))
    first, changed, events = _history(library, pid, items)
    revision_ids = list(dict.fromkeys(
        proof["revision_id"] for item in chain(items.values(), (row[3] for row in events if row[3]))
        for proof in item["evidence"]
    ))
    warnings = {}
    for offset in range(0, len(revision_ids), 500):
        batch = revision_ids[offset:offset + 500]
        marks = ",".join("?" for _ in batch)
        warnings.update(library.store.db.execute(
            f"SELECT id, warning FROM revisions WHERE id IN ({marks})", batch))

    def safe_item(item):
        return library.safe_item(item)

    stale = []
    for key, item in items.items():
        text = _preview(item["title"])
        if not text or not safe_item(item):
            continue
        proof = max(item["evidence"], key=lambda ev: _timestamp(ev["written"]), default=None)
        written = proof["written"] if proof else first.get(key)
        if key in changed:
            written = max(filter(None, (written, changed[key])), key=_timestamp)
        if not written:
            continue
        kind, state = item["kind"], "superseded" if key in retired else item["state"]
        linked = proof and proof["revision_id"] in warnings
        status = "Open · Likely complete" if state == "open" and item.get("assessment") == "likely_complete" else state.capitalize()
        if kind == "task" and library.task_review(key):
            status += " · Review changed decision"
        entry = _entry(f"{status} {kind}", written, text, kind, item_id=key,
                       revision_id=proof["revision_id"] if linked else None,
                       quote=proof["quote"][:_PREVIEW_LIMIT] if linked else None)
        entries.append(entry)
        unfinished = ((kind == "idea" and state in {"suggested", "open", "postponed"})
                      or (kind == "task" and state == "open"))
        if unfinished and date.fromisoformat(written[:10]) <= cutoff:
            stale.append(entry.copy())

    for action, at, title, item in events:
        text = _preview(title)
        if text and library.store.ai_text(title) and (item is None or safe_item(item)):
            key = item["id"] if item and item["id"] in items else None
            entries.append(_entry(action, at, text, "event", item_id=key))

    entries.sort(key=lambda entry: _timestamp(entry["written"]), reverse=True)
    stale.sort(key=lambda entry: _timestamp(entry["written"]), reverse=True)
    name = _preview(project["name"]) if library.store.ai_text(project["name"]) else "Project"
    description = _preview(project["description"]) if library.store.ai_text(project["description"]) else ""
    if not description:
        description = next((entry["text"] for entry in entries
                            if entry["kind"] == "readme" and not entry["historical"]), "")
    summary = [f"{name} ({_preview(project['status']) or 'status unavailable'})."]
    if description:
        summary.append(description)
    latest = next((entry for entry in entries if entry["kind"] == "commit" and not entry["historical"]), None)
    if latest:
        summary.append(f"Recent commit ({latest['written'][:10]}) — {latest['text']}")
    elif any(entry["kind"] == "commit" for entry in entries):
        summary.append("Only historical commits are available for this checkout.")
    for entry in [e for e in entries if e["kind"] in {"decision", "problem", "task"}][:3]:
        summary.append(f"{entry['label']} · {entry['text']}.")
    open_tasks = sum(item["kind"] == "task" and item["state"] == "open" for item in items.values())
    summary.append(f"Open tasks: {open_tasks}. Inactive ideas and tasks: {len(stale)}.")
    return dict(summary=" ".join(summary), entries=entries, stale=stale)
