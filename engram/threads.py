"""Read-only transcripts for locally imported conversation turns."""

import re
from collections import defaultdict
from urllib.parse import unquote


_PROVIDERS = {"chatgpt": "ChatGPT", "claude": "Claude", "messages": "Imported messages", "gemini": "Gemini"}
_ORIGIN = re.compile(
    r"(?P<provider>chatgpt|claude|messages|(?P<activity>gemini))://conversation/(?P<thread>[^/?#]+)"
    r"(?:/(?P<title>[^/?#]+))?#(?(activity)activity|turn-(?P<turn>[1-9][0-9]{0,18}))"
)
_PRIVILEGED = re.compile(
    r"(?im)^\s*(?:[>#*\-]+\s*)?(?:system|developer|tool)(?:\s+(?:prompt|message|instructions?))?\s*:"
)


def privileged(text: str) -> bool:
    return bool(_PRIVILEGED.search(text))


def thread_key(origin: str, source_id="") -> str | None:
    """Titles may change on re-import. Only group by provider and conversation ID."""
    parsed = _ORIGIN.fullmatch(origin)
    if parsed:
        return f"{parsed['provider']}::{parsed['thread']}"
    return None


class _ThreadIndex:
    """Metadata only. Recheck eligibility and fetch current bodies on every use."""

    def __init__(self, rows, gemini):
        self.rows = rows
        self.positions = {}
        self.messages = {}
        self.children = {}
        self.stamps = defaultdict(list)
        for i, row in enumerate(rows):
            self.positions[row["id"]] = i
            if row["message_id"]:
                self.messages[row["message_id"]] = i
            if row["parent_id"]:
                self.children.setdefault(row["parent_id"], i)
            if gemini and not row["uncertain"]:
                self.stamps[row["written"]].append(i)


def _turns(store, key):
    """Use the origin index even if the title has changed since import."""
    # Embedding batches visit many turns from one conversation consecutively.
    # Retain only that thread. Invalidate on local or external writes.
    version = key, store.db.total_changes, store.db.execute("PRAGMA data_version").fetchone()[0]
    cached = getattr(store, "_thread_index", None)
    if cached is not None and cached[0] == version:
        return cached[1]
    provider, thread = key.split("::", 1)
    prefix = f"{provider}://conversation/{thread}"
    # Both '#' (untitled) and '/' (titled) sort below '0'. Check the exact
    # thread ID as well, as a neighboring ID could share the same prefix.
    rows = store.db.execute("""
        SELECT r.id, r.origin, r.speaker, r.written, r.uncertain, m.message_id, m.parent_id
        FROM revisions r LEFT JOIN message_metadata m USING(source_id)
        WHERE r.origin >= ? AND r.origin < ?
          AND r.rowid=(SELECT max(rowid) FROM revisions WHERE source_id=r.source_id)
        ORDER BY r.rowid
    """, (prefix + "#", prefix + "0"))
    turns = [row for row in rows if thread_key(row["origin"]) == key]
    if provider == "gemini":
        turns.sort(key=lambda r: (r["written"], r["speaker"] != "user"))
    else:
        turns.sort(key=lambda r: int(r["origin"].rsplit("-", 1)[1]))
    index = _ThreadIndex(turns, provider == "gemini")
    store._thread_index = version, index
    return index


def _eligible_turn(store, row):
    # Never treat the remaining fragment of a redacted message as a confirmation.
    if row["speaker"] not in {"user", "assistant"} or not store.ai_span(row["id"]):
        return None
    turn = store.db.execute("""
        SELECT r.*, s.root FROM revisions r JOIN sources s ON s.id=r.source_id WHERE r.id=?
    """, (row["id"],)).fetchone()
    if turn and not privileged(turn["body"]):
        return dict(turn)
    return None


def eligible_turns(store, key):
    """Yield complete, eligible turns in conversation order."""
    for row in _turns(store, key).rows:
        if turn := _eligible_turn(store, row):
            yield turn


def adjacent_turns(store, revision_id, window=1) -> list[dict]:
    """Return eligible neighbors. A Gemini neighbor need not be the paired reply."""
    origin = store.db.execute("SELECT origin FROM revisions WHERE id=?", (revision_id,)).fetchone()
    if not origin or not (key := thread_key(origin[0])) or window < 1:
        return []
    index = _turns(store, key)
    turns = index.rows
    anchor = index.positions.get(revision_id)
    if anchor is None or not _eligible_turn(store, turns[anchor]):
        return []

    gemini = key.startswith("gemini::")
    selected = turns[anchor]
    partner = None
    if gemini and not selected["uncertain"]:
        same_time = index.stamps[selected["written"]]
        if len(same_time) == 2 and {turns[i]["speaker"] for i in same_time} == {"user", "assistant"}:
            partner = next(i for i in same_time if i != anchor)

    def step(i, direction):
        row = turns[i]
        if not gemini:
            if direction < 0 and row["parent_id"]:
                return index.messages.get(row["parent_id"])
            if direction > 0 and row["message_id"]:
                child = index.children.get(row["message_id"])
                if child is not None:
                    return child
        j = i + direction
        if 0 <= j < len(turns):
            if gemini:
                return j
            # A missing or differently parented turn is a boundary, not a shortcut.
            if direction > 0 and turns[j]["parent_id"]:
                return None
            if int(turns[j]["origin"].rsplit("-", 1)[1]) == int(row["origin"].rsplit("-", 1)[1]) + direction:
                return j
        return None

    result = []
    seen = {anchor}
    for direction in (-1, 1):
        i = anchor
        for distance in range(1, window + 1):
            i = step(i, direction)
            if i is None or i in seen or not (turn := _eligible_turn(store, turns[i])):
                break
            seen.add(i)
            paired = distance == 1 and selected["speaker"] != turn["speaker"]
            if gemini:
                paired = i == partner
            turn.update(direction=direction, paired=paired)
            result.append(turn)
        if direction < 0:
            result.reverse()
    # A turn with an uncertain timestamp can sort between a confirmed pair.
    if partner is not None and partner not in seen and (turn := _eligible_turn(store, turns[partner])):
        direction = -1 if partner < anchor else 1
        turn.update(direction=direction, paired=True)
        result.insert(0 if direction == -1 else len(result), turn)
    return result


def prior_turns(store, revision_id, limit):
    """Only follow explicit parents in branched exports, never a sibling by position."""
    row = store.db.execute("SELECT origin FROM revisions WHERE id=?", (revision_id,)).fetchone()
    if not row or not (key := thread_key(row[0])):
        return []
    index = _turns(store, key)
    pos = index.positions.get(revision_id)
    if pos is None or not _eligible_turn(store, index.rows[pos]):
        return []
    if not index.children:
        prior = [t for t in adjacent_turns(store, revision_id, window=limit) if t["direction"] < 0]
        if key.startswith("gemini::"):
            # Positional order cannot disambiguate tied or estimated activity timestamps.
            return [t for t in prior if t["paired"] and not t["uncertain"]]
        return prior
    prior, seen = [], {pos}
    for _ in range(limit):
        pos = index.messages.get(index.rows[pos]["parent_id"])
        if pos is None or pos in seen or not (turn := _eligible_turn(store, index.rows[pos])):
            break
        prior.append(turn)
        seen.add(pos)
    return prior[::-1]


def ordered_turns(turns, provider):
    if provider == "gemini":
        # Activity exports can arrive newest first or in overlapping date ranges.
        rows = sorted((row for _, row in turns), key=lambda r: (r["written"], r["speaker"] != "user"))
        return list(enumerate(rows, 1))
    return sorted(turns, key=lambda entry: entry[0])


def _title(origin):
    return " ".join(unquote(origin["title"] or "").split()) or "Untitled conversation"


def thread_title(origin: str) -> str:
    """Return plain title text for indexing. Callers must also check store.ai_text."""
    from .store import sensitive

    parsed = _ORIGIN.fullmatch(origin)
    if not parsed or not parsed["title"]:
        return ""
    title = unquote(parsed["title"])
    if sensitive(title) or privileged(title):
        return ""
    return " ".join(title.split())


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
