"""Keep short, self-contained questions in Conversations without using them as AI evidence."""

from collections import defaultdict
import re

from .conversation_catalog import _GEMINI
from .search import fold
from .threads import _ORIGIN
from .work_queue import WorkQueue


def sync_chat_jobs(store):
    """Pause only automatic extraction for imported sources. Vectors have a separate queue."""
    with store.db as db:
        if store.get("index_chats_only", False):
            db.execute("""UPDATE ai_jobs SET state='cancelled',reason='Index only',token=''
                WHERE manual=0 AND state IN ('pending','running','failed')
                AND revision_id IN (SELECT id FROM revisions WHERE origin GLOB 'gemini://*'
                    OR origin GLOB 'chatgpt://conversation/*' OR origin GLOB 'claude://conversation/*'
                    OR origin GLOB 'messages://conversation/*')""")
            WorkQueue._finish_rescans(db)
        else:
            db.execute("""UPDATE ai_jobs SET state='pending',ready=0,reason='',rescan_id=NULL
                WHERE state='cancelled' AND reason='Index only'""")


_QUESTION = re.compile(
    r"^(?:please |hey |hi )?(?:how (?:do (?:i|you)|can i|to|much|many|long|far|old|does|is)|"
    r"what (?:is|are|does|s)|who (?:is|was)|where (?:is|are)|when (?:is|was)|"
    r"why (?:is|does|are)|(?:can|could) you (?:explain|translate|define|tell me)|"
    r"explain|define|translate|convert|recipe for|what's|whats)\b|"
    r"\b(?:nasil (?:yapilir|pisirilir|hazirlanir|olur|yaparim|pisiririm|yapabilirim|calisir)|"
    r"ne demek|nedir|kimdir|kac (?:kalori|dakika|derece)|tarifi)\b")
_PERSONAL = re.compile(
    r"\b(?:my|mine|our|we|me and|i (?:am|have|want|need|prefer|like|plan|decided|always)|"
    r"remember|remind|project|deadline|todo|decision|benim|bizim|proje\w*|hatirla\w*|"
    r"istiyorum|seviyorum|tercih|karar|gorev\w*)\b|https?://|[`{}=]|\bi['’](?:m|ve|ll)\b")


def _one_off(text, projects):
    if not text or len(text) > 180 or "\n" in text:
        return False
    text = fold(text.strip())
    return bool(_QUESTION.search(text) and not _PERSONAL.search(text)
                and not re.search(r"[.!?;]\s*\w", text)
                and not any(name in text for name in projects))


def _chats(store):
    # Load only short prompts and identifiers. Large replies stay on disk.
    groups = defaultdict(list)
    for row in store.db.execute("""
        SELECT r.id, r.source_id, r.speaker, r.origin, r.written, r.uncertain,
               CASE WHEN r.speaker='user' THEN substr(r.body,1,181) END AS prompt
        FROM revisions r WHERE r.speaker IN ('user','assistant')
          AND (r.origin GLOB '*://conversation/*' OR r.origin GLOB 'gemini://*')
          AND r.rowid=(SELECT MAX(rowid) FROM revisions WHERE source_id=r.source_id)
    """):
        match = _ORIGIN.fullmatch(row["origin"])
        if match:
            key = f"{match['provider']}::{match['thread']}"
        elif _GEMINI.fullmatch(row["origin"]):
            key = "gemini::" + row["source_id"]
        else:
            continue
        groups[key].append(row)
    return groups


def apply_history(store, projects, *, key=None, enabled=True, exchange=None):
    """Mark whole chats, including older revisions. Explicit choices survive reimports."""
    groups = _chats(store)
    if key is not None and key not in groups:
        raise ValueError("This conversation is no longer available.")
    names = {fold(name) for project in projects.values()
             for name in (project["name"], *project["aliases"]) if len(name) >= 3}
    hidden = store.history_sources()
    whole = store.history_sources(whole_only=True)
    allowed = store.history_sources(enabled=False)
    if exchange is not None:
        rows = groups.get(key, ())
        anchor = next((r for r in rows if r["id"] == exchange), None)
        if not anchor or not key.startswith("gemini::") or any(r["source_id"] in whole for r in rows):
            raise ValueError("Select an exchange in an indexed Gemini chat.")
        pair = [r for r in rows if r["id"] == exchange or (
            not anchor["uncertain"] and not r["uncertain"] and r["written"] == anchor["written"])]
        if len({r["speaker"] for r in pair}) != len(pair):
            raise ValueError("These activity timestamps are ambiguous.")
        changed = {r["source_id"] for r in pair} - (hidden if enabled else allowed)
        set_history_sources(store, changed, hide=enabled, exchange=True)
        return int(bool(changed))
    changed = set()
    count = 0
    for ident, rows in groups.items():
        sources = {r["source_id"] for r in rows}
        if key is not None:
            if ident != key:
                continue
        elif not sources.intersection(whole):
            if not enabled or sources.intersection(allowed) or sources.intersection(hidden):
                continue
            prompts = [r["prompt"] for r in rows if r["speaker"] == "user"]
            if len(prompts) != 1 or not _one_off(prompts[0], names):
                continue
        pending = sources - (whole if enabled or key is None else allowed)
        if pending:
            count += 1
            changed.update(pending)
    set_history_sources(store, changed, hide=enabled or key is None)
    return count


def set_history_sources(store, changed, *, hide, exchange=False):
    if not changed:
        return
    value = ('"exchange"' if exchange else "true") if hide else "false"
    with store.db as db:
        db.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)",
                       (("chat-history:" + sid, value) for sid in changed))
        if hide:
            db.executemany("""UPDATE ai_jobs SET state='complete',token='',reason=''
                WHERE revision_id IN (SELECT id FROM revisions WHERE source_id=?)
                AND state IN ('pending','running','failed')""", ((sid,) for sid in changed))
            WorkQueue._finish_rescans(db)
        elif not store.get("index_chats_only", False):
            db.executemany("""UPDATE ai_jobs SET state='pending',ready=0,attempts=0,reason='',token='',
                rescan_id=NULL,manual=0 WHERE operation='classify' AND revision_id=(
                    SELECT id FROM revisions WHERE source_id=? ORDER BY rowid DESC LIMIT 1)""",
                           ((sid,) for sid in changed))
        store.invalidate_ai()
    store.invalidate_index()
