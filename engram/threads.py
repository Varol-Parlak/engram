"""Read-only transcripts for locally imported conversation turns."""

import re
from urllib.parse import unquote


_PROVIDERS = {"chatgpt": "ChatGPT", "claude": "Claude", "messages": "Imported messages", "gemini": "Gemini"}
_ORIGIN = re.compile(
    r"(?P<provider>chatgpt|claude|messages|(?P<activity>gemini))://conversation/(?P<thread>[^/?#]+)"
    r"(?:/(?P<title>[^/?#]+))?#(?(activity)activity|turn-(?P<turn>[1-9][0-9]{0,18}))"
)


def ordered_turns(turns, provider):
    if provider == "gemini":
        # Activity exports can arrive newest first or in overlapping date ranges.
        rows = sorted((row for _, row in turns), key=lambda r: (r["written"], r["speaker"] != "user"))
        return list(enumerate(rows, 1))
    return sorted(turns, key=lambda entry: entry[0])


def _title(origin):
    return " ".join(unquote(origin["title"] or "").split()) or "Untitled conversation"


def thread_label(origin: str) -> str:
    """Return readable provenance for a threaded turn."""
    parsed = _ORIGIN.fullmatch(origin)
    if parsed is None:
        return origin
    if parsed["activity"]:
        return f"Gemini / Chat {parsed['thread']}"
    return f"{_PROVIDERS[parsed['provider']]} / {_title(parsed)} / Turn {parsed['turn']}"


def get_thread(store, revision_id: str) -> list[dict]:
    """Return the selected revision and the latest revision of each sibling turn."""
    selected = store.db.execute("SELECT origin, source_id FROM revisions WHERE id=?",
                                (revision_id,)).fetchone()
    parsed = _ORIGIN.fullmatch(selected["origin"]) if selected else None
    if parsed is None:
        return []

    # Titles can change on reimport. Match the provider and encoded thread ID.
    prefix = f"{parsed['provider']}://conversation/{parsed['thread']}"
    rows = store.db.execute("""
        SELECT r.* FROM revisions r
        WHERE substr(r.origin, 1, ?) = ? AND substr(r.origin, ?, 1) IN ('/', '#')
          AND (r.id = ? OR (r.source_id <> ?
               AND r.rowid = (SELECT MAX(rowid) FROM revisions WHERE source_id = r.source_id)))
        ORDER BY r.rowid
        """, (len(prefix), prefix, len(prefix) + 1, revision_id, selected["source_id"]))
    turns = []
    for row in rows:
        origin = _ORIGIN.fullmatch(row["origin"])
        if origin is not None:
            turns.append((int(origin["turn"] or 0), dict(row)))
    return [row for _, row in ordered_turns(turns, parsed["provider"])]


def branch_context(store, revision_id: str, limit=6) -> list[dict]:
    """Read earlier eligible messages connected by explicit parent links."""
    selected = store.db.execute("""
        SELECT m.*, r.rowid AS selected_row FROM revisions r JOIN message_metadata m USING(source_id)
        WHERE r.id=?
    """, (revision_id,)).fetchone()
    if selected is None:
        return []
    parent = selected["parent_id"]
    seen = {selected["message_id"]}
    turns = []
    while parent and parent not in seen and len(seen) <= limit:
        seen.add(parent)
        row = store.db.execute("""
            SELECT r.*, m.message_id, m.parent_id, m.conversation_id
            FROM message_metadata m JOIN revisions r USING(source_id)
            WHERE m.conversation_id=? AND m.message_id=? AND r.rowid < ?
            ORDER BY r.rowid DESC LIMIT 1
        """, (selected["conversation_id"], parent, selected["selected_row"])).fetchone()
        if row is None:
            break
        # A private intervening turn can change the meaning of a reply.
        if not store.ai_span(row["id"]):
            break
        turns.append(dict(row))
        parent = row["parent_id"]
    return turns[::-1]
