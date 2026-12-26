"""A read-only overview of current project work."""
from collections import Counter
from datetime import datetime, timezone
from textwrap import shorten

from .store import sensitive


def _display(text, default="", limit=120):
    if sensitive(text):
        return default
    text = " ".join(text.split())
    return text if len(text) <= limit else shorten(text, limit, placeholder="…")


def _dashboard_rows(library):
    if not library.store.ai_available():
        return [], Counter(), Counter()
    active = {pid: project for pid, project in library.projects.items() if project["status"] == "active"}
    tasks, ideas, latest = Counter(), Counter(), {}
    if not active:
        return [], tasks, ideas

    def record(pid, written):
        if pid not in active or not written:
            return
        stamp = datetime.fromisoformat(written)
        stamp = stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
        if pid not in latest or stamp > latest[pid]:
            latest[pid] = stamp

    for item in library.items.values():
        pid, kind, state = item["project_id"], item["kind"], item["state"]
        if pid in active and library.safe_item(item):
            if kind == "task" and state == "open":
                tasks[pid] += 1
            if kind == "idea" and state in {"suggested", "open", "postponed"}:
                ideas[pid] += 1

    for event in library.events:
        if event["seq"] in library.disabled:
            continue
        data = event["data"]
        for pid, project in data.get("projects", {}).items():
            if project:
                record(pid, event["at"])
        for item in data.get("items", {}).values():
            if item:
                record(item["project_id"], event["at"])

    # Read timestamps in one pass. The selected project's timeline handles preview safety.
    for root, written in library.store.db.execute("""
        WITH references_only AS (
            SELECT s.root, r.written, lower(replace(r.origin, char(92), '/')) AS origin
            FROM sources s JOIN revisions r ON r.source_id = s.id
            WHERE s.root GLOB 'project:*' AND r.speaker = 'reference' AND r.warning = 0
        ), latest_reference AS (
            SELECT root, written, row_number() OVER (
                PARTITION BY root ORDER BY julianday(written) DESC
            ) AS position
            FROM references_only
            WHERE origin LIKE 'git://%' OR origin GLOB '*/readme'
                OR origin GLOB '*/readme.md' OR origin GLOB '*/readme.txt'
                OR origin IN ('readme', 'readme.md', 'readme.txt')
        )
        SELECT root, written FROM latest_reference WHERE position = 1
    """):
        record(root.removeprefix("project:"), written)

    rows = [(pid, _display(project["name"], "Project"), latest.get(pid)) for pid, project in active.items()]
    rows.sort(key=lambda row: row[1].casefold())
    rows.sort(key=lambda row: row[2] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return rows, tasks, ideas
