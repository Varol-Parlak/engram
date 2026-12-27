"""Read-only local question answering. No conversations or answers are persisted."""
from contextlib import closing
from dataclasses import replace
from time import monotonic
from . import fusion, query_planner
from .threads import adjacent_turns
from calendar import monthrange
from datetime import date, timedelta
import re
import sqlite3

from . import answer_model, ask_retrieval, chat_history, intelligence, local_model, model_settings
from .library import Library
from .local_model import ModelError
from .store import Store
from .search import fold, score


# Baseline warm answers took ~4s, cold start ~13s. Leave two warm calls
# for generation and verification even if search is slow.
BUDGET = 30
RESERVE = 8
MAX_ROUNDS = 2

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
        end = monotonic() + (BUDGET * 2 if settings.think else BUDGET)
        with local_model.request_guard(current), local_model.deadline(end):
            response = _respond(database, question, project, since, until, history, current, end)
        if not current():
            return result("The library changed. Ask again to use the current evidence.")
        for row in response["sources"]:
            for private in ("group", "anchor", "turn_digest", "thread_key", "offset"):
                row.pop(private, None)
        return response


def _respond(database, question, project, since, until, history, current, end):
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
    with closing(Store.reader(database)) as store:
        settings = model_settings.Settings.from_store(store)
        library = Library(store)
        if project and project not in library.projects:
            return result("The selected project is no longer available.")
        try:
            generation = answer_model.prepare(question, history, settings)
        except answer_model.ContextLimit:
            return result(_CONTEXT_ERROR)
        with local_model.deadline(end - RESERVE):
            plan = query_planner.plan(library, question, history, settings, today=date.today(),
                                      project=project, since=since, until=until)
        if not current():
            return result()
        limit = min(1400, max(900, generation.room // 3))
        previous, promote, seen = [], [], set()
        best = None
        for attempt in range(MAX_ROUNDS):
            if not current() or (attempt and monotonic() >= end - RESERVE):
                break
            evidence = fusion.Evidence(library, plan)
            try:
                with local_model.deadline(end - RESERVE):
                    vectors = evidence.vectors(current)
            except (sqlite3.Error, ModelError, OSError):
                vectors = []
            if not current():
                return result()
            store.db.execute("BEGIN")
            try:
                ranked = list(evidence.ranked(vectors, limit))
                pool = [*promote, *ranked, *previous]
                candidates = evidence.select(pool, limit, 18)
                sources = candidates[:12]
            finally:
                store.db.rollback()
            if not current():
                return result()
            keys = {(r["revision_id"], r["group"], r["text"]) for r in sources}
            if attempt and not keys - seen:
                break
            seen.update(keys)
            claims = []
            if sources:
                try:
                    claims = answer_model.answer(question, sources, history, settings=settings,
                                                 plan=generation, verify=True)
                except answer_model.ContextLimit:
                    return best or result(f"{_CONTEXT_ERROR} Matching passages are below.", sources,
                                          generation_model=settings.model)
                except ModelError:
                    return best or dict(result(f"Local answer unavailable. Check Ollama and {settings.model}. "
                                               "Matching passages are below.", sources,
                                               generation_model=settings.model), generation_available=False)
                if not current():
                    return result()
                missing = next((c["missing"] for c in claims if c.get("missing")), "")
                # A tail-only citation in a full shortlist warrants a second look.
                cited = [ref["source"] for claim in claims for ref in claim.get("citations", ())
                         if "source" in ref]
                weak = len(sources) == 12 and cited and min(cited) > len(sources) // 2
                if claims and not missing and (attempt or not weak):
                    return dict(result(sources=sources, claims=claims, generation_model=settings.model),
                                generation_available=True)
                if not best or len(claims) > len(best["claims"]):
                    best = dict(result("" if claims else "I couldn't verify an answer from these passages.",
                                       sources, claims, settings.model), generation_available=True)
            else:
                missing = ""
            if attempt + 1 >= MAX_ROUNDS or monotonic() >= end - RESERVE or not current():
                break
            with local_model.deadline(end - RESERVE):
                queries, keep, earlier = query_planner.refine(store, question, settings, candidates, missing)
            if not current():
                return result()
            promote = [candidates[i-1] for i in keep]
            for i in earlier:
                rid = candidates[i-1]["revision_id"]
                if rid:
                    for turn in reversed(adjacent_turns(store, rid, window=3)):
                        if turn["direction"] < 0:
                            row = evidence.source(turn["id"], 0, limit, limit)
                            if row:
                                promote.append(row)
            fresh = tuple(q for q in queries if q not in plan.queries)
            if not fresh and not promote:
                break
            previous = candidates
            plan = replace(plan, queries=(question, *fresh))
        if best:
            return best
        count = chat_history.matching_history_count(library, question, project=plan.project,
                                                   since=plan.since, until=plan.until)
        if count:
            messages = "message is" if count == 1 else "messages are"
            return result(f"No matching active evidence found ({count} matching {messages} marked "
                          "'History only' in Conversations — include them in search if you want Ask to cite them).")
        return result("No matching evidence found. Try a different question or widen the filters.")
