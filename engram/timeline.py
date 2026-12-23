"""Read-only project activity from saved references and library history."""
from datetime import date, datetime, timedelta, timezone
from itertools import chain
from pathlib import PureWindowsPath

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


def _readme_excerpt(body):
    fence = None
    for raw in body.splitlines():
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            if fence is None:
                fence = line[:3]
            elif line.startswith(fence):
                fence = None
        elif fence is None and line and not line.startswith(("#", "[!", "!", "<")):
            return line[:_PREVIEW_LIMIT]
    return ""


def _references(library, pid):
    for row in library.store.db.execute("""
        SELECT r.id, r.origin, r.written, r.body FROM sources s
        JOIN revisions r ON r.source_id = s.id
        WHERE s.root = ? AND r.speaker = 'reference' AND r.warning = 0
        ORDER BY r.rowid DESC
    """, ("project:" + pid,)):
        origin, body = row["origin"], row["body"]
        if sensitive(body) or sensitive(origin):
            continue
        if origin.startswith(f"git://{pid}/"):
            label, kind = "Git commit", "commit"
            quote = body.split("\n", 1)[0].strip()[:_PREVIEW_LIMIT]
        else:
            label, kind = PureWindowsPath(origin).name, "readme"
            if label.casefold() not in {"readme.md", "readme.txt", "readme"}:
                continue
            quote = _readme_excerpt(body)
        yield _entry(label, row["written"], _preview(quote) or label, kind,
                     revision_id=row["id"], quote=quote or None)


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
    items = {key: item for key, item in library.items.items() if item["project_id"] == pid}
    entries = list(_references(library, pid))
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
        return all(not warnings.get(proof["revision_id"]) and not sensitive(proof["quote"])
                   for proof in item["evidence"])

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
        kind, state = item["kind"], item["state"]
        linked = proof and proof["revision_id"] in warnings
        entry = _entry(f"{state.capitalize()} {kind}", written, text, kind, item_id=key,
                       revision_id=proof["revision_id"] if linked else None,
                       quote=proof["quote"][:_PREVIEW_LIMIT] if linked else None)
        entries.append(entry)
        unfinished = ((kind == "idea" and state in {"suggested", "open", "postponed"})
                      or (kind == "task" and state == "open"))
        if unfinished and date.fromisoformat(written[:10]) <= cutoff:
            stale.append(entry.copy())

    for action, at, title, item in events:
        text = _preview(title)
        if text and (item is None or safe_item(item)):
            key = item["id"] if item and item["id"] in items else None
            entries.append(_entry(action, at, text, "event", item_id=key))

    entries.sort(key=lambda entry: _timestamp(entry["written"]), reverse=True)
    stale.sort(key=lambda entry: _timestamp(entry["written"]), reverse=True)
    name = _preview(project["name"]) or "Project"
    description = _preview(project["description"])
    if not description:
        description = next((entry["text"] for entry in entries
                            if entry["kind"] == "readme" and entry["quote"]), "")
    summary = [f"{name} ({_preview(project['status']) or 'status unavailable'})."]
    if description:
        summary.append(description)
    latest = next((entry for entry in entries if entry["kind"] == "commit"), None)
    if latest:
        summary.append(f"Recent commit ({latest['written'][:10]}) — {latest['text']}")
    open_tasks = sum(item["kind"] == "task" and item["state"] == "open" for item in items.values())
    summary.append(f"Open tasks: {open_tasks}. Inactive ideas and tasks: {len(stale)}.")
    return dict(summary=" ".join(summary), entries=entries, stale=stale)
