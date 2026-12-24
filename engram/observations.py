"""Read-through project evidence. Retain revisions, never cache derived text."""
from pathlib import PureWindowsPath


def current_reference(store, rid):
    row = store.db.execute("""SELECT r.origin,r.source_id,s.root FROM revisions r JOIN sources s ON s.id=r.source_id
                             WHERE r.id=? AND r.speaker='reference'""", (rid,)).fetchone()
    if not row or not row["root"].startswith("project:"):
        return False
    pid = row["root"].removeprefix("project:")
    prefix = f"git://{pid}/"
    if row["origin"].startswith(prefix):
        return row["origin"].removeprefix(prefix) in store.get("observed-head:" + pid, [])
    if PureWindowsPath(row["origin"]).name.casefold() not in {"readme.md", "readme.txt", "readme"}:
        return False
    latest = store.db.execute("SELECT id FROM revisions WHERE source_id=? ORDER BY rowid DESC LIMIT 1",
                              (row["source_id"],)).fetchone()
    return bool(latest and latest[0] == rid)


def excerpt(body, limit=240):
    fence = None
    for raw in body.splitlines():
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            if fence is None:
                fence = line[:3]
            elif line.startswith(fence):
                fence = None
        elif fence is None and line and not line.startswith(("#", "[!", "!", "<")):
            return line[:limit]
    return ""


def history(library, pid):
    store = library.store
    reachable = store.get("observed-head:" + pid)
    seen_readme = False
    for rid, origin, written in store.db.execute("""
            SELECT r.id, r.origin, r.written FROM sources s JOIN revisions r ON r.source_id=s.id
            WHERE s.root=? AND r.speaker='reference' ORDER BY r.rowid DESC""", ("project:" + pid,)):
        if origin.startswith(f"git://{pid}/"):
            kind, label = "commit", "Git commit"
            historical = reachable is not None and origin.rsplit("/", 1)[1] not in reachable
        else:
            label = PureWindowsPath(origin).name
            if label.casefold() not in {"readme.md", "readme.txt", "readme"}:
                continue
            kind, historical, seen_readme = "readme", seen_readme, True
        if not store.ai_text(origin):
            continue
        for _, part in store.ai_segments(rid):
            quote = part.splitlines()[0].strip()[:240] if kind == "commit" else excerpt(part)
            if quote and store.ai_text(quote):
                yield dict(label=label, revision_id=rid, written=written, kind=kind, quote=quote,
                           historical=historical)
                break


def profile(library, pid):
    """The two latest README observations and three recent reachable commits."""
    docs, commits = [], []
    for row in history(library, pid):
        if row["kind"] == "readme" and len(docs) < 2:
            docs.append(row)
        elif row["kind"] == "commit" and not row["historical"] and len(commits) < 3:
            commits.append(row)
        if len(docs) == 2 and len(commits) == 3:
            break
    return docs + commits
