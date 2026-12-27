"""Read-only local question answering. No conversations or answers are persisted."""
from contextlib import closing
from calendar import monthrange
from datetime import date, timedelta
import re
import sqlite3

from . import answer_model, ask_retrieval, chat_history, intelligence, local_model, model_settings
from .library import Library
from .local_model import ModelError
from .store import Store
from .search import fold, score


_CONTEXT_ERROR = "The model context is too small. Shorten the question or increase the context size."
_NOMIC_QUERY_BUDGET = 1700  # Leave room for the prefix and estimation error in Nomic's 2048 tokens.


def relative_start(question, today):
    """Understand common English and Turkish rolling windows unless a date was set."""
    numbers = {"one": 1, "two": 2, "three": 3, "six": 6, "twelve": 12,
               "bir": 1, "iki": 2, "uc": 3, "alti": 6, "on iki": 12}
    match = re.search(r"\b(?:past|last|previous|son|gecen)\s+(?:(\d{1,3}|"
                      + "|".join(numbers) + r")\s+)?(days?|weeks?|months?|years?|gun|hafta|ay|yil)"
                      r"(?:da|de|dir|dur)?\b", fold(question))
    if not match:
        return ""
    count, unit = match.groups()
    n = int(count) if count and count.isdigit() else numbers.get(count, 1)
    if unit.startswith(("day", "week")) or unit in {"hafta", "gun"}:
        return (today - timedelta(days=n * (7 if unit.startswith(("week", "hafta")) else 1))).isoformat()
    year, month = divmod(today.year * 12 + today.month - 1 - n * (
        12 if unit.startswith(("year", "yil")) else 1), 12)
    return date(year, month + 1, min(today.day, monthrange(year, month + 1)[1])).isoformat()


def result(error="", sources=None, claims=None, generation_model=None):
    data = dict(claims=claims or [], sources=sources or [], error=error)
    if generation_model:
        data["generation_model"] = generation_model
    return data


def _merge_semantic(primary, secondary):
    """Interleave original and translated hits so neither language crowds out the other."""
    best = {}
    for key, offset, similarity in (*primary, *secondary):
        best[key, offset] = max(best.get((key, offset), -1), similarity)
    merged = []
    seen = set()
    for index in range(max(len(primary), len(secondary))):
        for rows in (primary, secondary):
            if index < len(rows):
                ident = rows[index][0], rows[index][1]
                if ident not in seen:
                    seen.add(ident)
                    merged.append((ident[0], ident[1], best[ident]))
    return merged


def _semantic_hits(path, query, store):
    # Nomic has a shorter context than the chat model. Clip only the embedding input.
    if not path.is_file():
        return []
    while model_settings.estimate_tokens(query) > _NOMIC_QUERY_BUDGET:
        query = answer_model._clip_history(query, len(query) * 3 // 4)
    if not store.ai_text(query) or not ask_retrieval._safe(query):
        return []
    try:
        return intelligence.lookup(path, query, store.path, store.ai_epoch())
    except (sqlite3.Error, ModelError, OSError):
        return []  # Both languages can still use lexical search.


def _needs_translation(query, sources, hits):
    """Measure confidence on distinct in-scope records, ignoring weak or repetitive chunks."""
    if hits and max(hit[2] for hit in hits) < 0.76:
        return True
    terms = ask_retrieval._terms(query)
    target = max(1.0, 0.6 * score(terms, terms, semantic=False))
    strong_vectors = {key for key, _, similarity in hits if similarity >= 0.55}
    strong = set()
    for row in sources:
        key = ("r:" + row["revision_id"] if row["revision_id"] else
               "i:" + row["item_id"] if row["item_id"] else "p:" + row["project_id"])
        if hits and key not in strong_vectors:
            continue
        if score(terms, row["text"], semantic=False) >= target:
            strong.add(key)
            if len(strong) >= 3:
                return False
    return True


def _translation(query, settings, store):
    if not ask_retrieval._safe(query) or not store.ai_text(query):
        return ""
    try:
        alt = answer_model.translated_query(query, settings)
    except (sqlite3.Error, ModelError, OSError):
        return ""
    if alt and fold(alt) != fold(query) and ask_retrieval._safe(alt) and store.ai_text(alt):
        return alt
    return ""


def respond(database, question, project=None, since="", until="", history=(), cancelled=None):
    """Retrieve on an independent read snapshot and release it before generation."""
    with closing(Store.reader(database)) as guard:
        epoch = guard.ai_epoch()
        settings = model_settings.Settings.from_store(guard)

        def current():
            return (not (cancelled and cancelled.is_set()) and guard.ai_available()
                    and guard.ai_epoch() == epoch and model_settings.Settings.from_store(guard) == settings)

        if not current() or not guard.ai_text(question) or not ask_retrieval._safe(question):
            return result("AI is paused or this question includes excluded text.")
        history = [(q, a) for q, a in history if guard.ai_text(q) and guard.ai_text(a)
                   and ask_retrieval._safe(q) and ask_retrieval._safe(a)]
        with local_model.request_guard(current):
            response = _respond(database, question, project, since, until, history, cancelled)
        if not current():
            return result("The library changed. Ask again to use the current evidence.")
        return response


def _respond(database, question, project, since, until, history, cancelled):
    question = question.strip()
    if not question:
        return result("Enter a question.")
    try:
        for stamp in (since, until):
            if stamp and date.fromisoformat(stamp).isoformat() != stamp:
                raise ValueError
        if since and until and since > until:
            raise ValueError
    except ValueError:
        return result("Check the date range. Use YYYY-MM-DD.")
    history = list(history)[-ask_retrieval.HISTORY_LIMIT:]
    if not since and not until:
        today = date.today()
        since = relative_start(question, today)
        if not since and ask_retrieval.is_followup(question):
            for previous, _ in reversed(history):
                since = relative_start(previous, today)
                if since or not ask_retrieval.is_followup(previous):
                    break
        if since:
            until = today.isoformat()
    if cancelled and cancelled.is_set():
        return result()
    with closing(Store.reader(database)) as store:
        settings = model_settings.Settings.from_store(store)
        try:
            plan = answer_model.prepare(question, history, settings)
        except answer_model.ContextLimit:
            return result(_CONTEXT_ERROR)
        path = database.parent / "vectors.sqlite3"
        hits = _semantic_hits(path, "\n".join((question, *plan.followups)), store)
        if cancelled and cancelled.is_set():
            return result()
        scope = dict(project=project, since=since, until=until)
        options = dict(**scope, followups=plan.followups, excerpt_limit=max(900, plan.room // 3))
        store.db.execute("BEGIN")
        library = Library(store)
        if project and project not in library.projects:
            return result("The selected project is no longer available.")
        sources = ask_retrieval.retrieve(library, question, semantic=hits, **options)
        query = " ".join((question, *plan.followups[-1:]))
        alt = ""
        if _needs_translation(query, sources, hits) and not (cancelled and cancelled.is_set()):
            # Never hold a library read transaction across slow model requests.
            store.db.rollback()
            alt = _translation(query, settings, store)
            if cancelled and cancelled.is_set():
                return result()
            if alt:
                hits = _merge_semantic(hits, _semantic_hits(path, alt, store))
            store.db.execute("BEGIN")
            if alt:
                library = Library(store)
                sources = ask_retrieval.retrieve(library, question, semantic=hits, alt_query=alt, **options)
        if cancelled and cancelled.is_set():
            return result()
        if not sources:
            terms = ask_retrieval._terms(" ".join((query, alt)))
            count = chat_history.matching_history_count(library, terms, **scope)
            if count:
                messages = "message is" if count == 1 else "messages are"
                return result(f"No matching active evidence found ({count} matching {messages} marked "
                              "'History only' in Conversations — include them in search if you want Ask to cite them).")
    if not sources:
        return result("No matching evidence found. Try a different question or widen the filters.")
    if cancelled and cancelled.is_set():
        return result()
    try:
        claims = answer_model.answer(question, sources, history, settings=settings, plan=plan, verify=True)
    except answer_model.ContextLimit:
        return result(f"{_CONTEXT_ERROR} Matching passages are below.", sources, generation_model=settings.model)
    except ModelError:
        return dict(result(f"Local answer unavailable. Check Ollama and {settings.model}. Matching passages are below.",
                           sources, generation_model=settings.model), generation_available=False)
    if not claims:
        return dict(result("I couldn't verify an answer from these passages.", sources,
                           generation_model=settings.model), generation_available=True)
    return dict(result(sources=sources, claims=claims, generation_model=settings.model), generation_available=True)
