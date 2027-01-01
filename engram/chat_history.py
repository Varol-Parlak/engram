"""Keep short, self-contained questions in Conversations without using them as AI evidence."""

from collections import defaultdict
from contextlib import closing
import re
import sqlite3

from . import search, threads
from .conversation_catalog import _GEMINI
from .search import fold
from .store import _fts_norm, _fts_query, sensitive
from .threads import _ORIGIN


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


_TRIVIAL = re.compile(
    r"\b(?:translate|translation|cevir|ne demek|recipe|tarifi|pisirilir|pisiririm|"
    r"how (?:do i |to )(?:cook|bake)|(?:make|prepare) (?:pasta|soup|pizza|bread)|"
    r"(?:makarna|corba|pilav) nasil yapilir|capital of|birthday of|how old is|baskenti)\b")
_TECHNICAL = re.compile(
    r"```|~~~|(?:^|\n)\s*(?:2[.)]|step 2|adim 2)\s|"
    r"\b(?:debug\w*|traceback|architecture|architectural|mimari\w*|api|database|sql\w*|"
    r"yazilim\w*|veritabani\w*|python|javascript|compiler|stack trace|migration|function)\b")


def _one_off(text, reply=""):
    if not text or len(text) > 180 or "\n" in text:
        return False
    text = fold(text.strip())
    if not _QUESTION.search(text) or _PERSONAL.search(text) or re.search(r"[.!?;]\s*\w", text):
        return False
    return bool(_TRIVIAL.search(text) or (len(reply) <= 600 and not _TECHNICAL.search(text + "\n" + fold(reply))))


def matching_history_count(store, query, *, since="", until=""):
    """Count eligible hidden messages locally. Never expose their contents to retrieval."""
    hidden = store.history_sources()
    if not hidden or not query:
        return 0
    expr = _fts_query(*search._query_features(query, False))
    if not expr:
        return 0
    exclusions = store._exclusions()

    def messages():
        for sid in hidden:
            row = store.db.execute("""
                SELECT r.id, r.written, r.body, r.warning, r.origin
                FROM revisions r WHERE r.source_id=? ORDER BY r.rowid DESC LIMIT 1
            """, (sid,)).fetchone()
            if (not row or row["warning"] or since and row["written"][:10] < since
                    or until and row["written"][:10] > until):
                continue
            body = row["body"]
            if sensitive(body) or threads.privileged(body):
                continue
            segments = [text for _, text in exclusions.segments(row["id"], body) if text.strip()]
            if segments:
                title = threads.thread_title(row["origin"])
                if title and not any(exclusions.copied(title)):
                    segments.append(title)
                yield (_fts_norm("\n".join(segments)),)

    # A separate, contentless index cannot return snippets or affect active IDF.
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE hidden USING fts5(body, content='', tokenize='unicode61 remove_diacritics 2')")
        db.executemany("INSERT INTO hidden(body) VALUES (?)", messages())
        return db.execute("SELECT count(*) FROM hidden WHERE hidden MATCH ?", (expr,)).fetchone()[0]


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


def apply_history(store, *, key=None, enabled=True, exchange=None):
    """Mark whole chats, including older revisions. Explicit choices survive reimports."""
    groups = _chats(store)
    if key is not None and key not in groups:
        raise ValueError("This conversation is no longer available.")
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
            if len(prompts) != 1 or not _one_off(prompts[0]):
                continue
            # Inspect only likely one-offs. The 601st character is enough to
            # distinguish a long explanation from a short, disposable answer.
            replies = (store.db.execute("SELECT substr(body,1,601) FROM revisions WHERE id=?",
                                        (row["id"],)).fetchone()[0]
                       for row in rows if row["speaker"] == "assistant")
            if any(not _one_off(prompts[0], reply) for reply in replies):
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
                AND operation='contextualize' AND state IN ('pending','running','failed')""",
                ((sid,) for sid in changed))
        store.invalidate_ai()
    store.invalidate_index()
    from .intelligence import prune_excluded
    prune_excluded(store)
