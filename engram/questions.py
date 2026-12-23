"""Read-only local question answering. No conversations or answers are persisted."""
from contextlib import closing
from calendar import monthrange
from datetime import date, timedelta
import re
import sqlite3

from . import answer_model, ask_retrieval, intelligence
from .library import Library
from .local_model import ModelError
from .store import Store
from .search import fold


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


def result(error="", sources=None, claims=None):
    return dict(claims=claims or [], sources=sources or [], error=error)


def respond(database, question, project=None, since="", until="", history=(), cancelled=None):
    """Retrieve on an independent read snapshot and release it before generation."""
    question = question.strip()
    if not question or len(question) > 2000:
        return result("Enter a question up to 2,000 characters long.")
    try:
        for stamp in (since, until):
            if stamp and date.fromisoformat(stamp).isoformat() != stamp:
                raise ValueError
        if since and until and since > until:
            raise ValueError
    except ValueError:
        return result("Check the date range. Use YYYY-MM-DD.")
    history = list(history)[-4:]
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
    query = question
    if history and len(question.split()) <= 7:
        query += " " + history[-1][0][:200]
    path = database.parent / "vectors.sqlite3"
    hits = []
    if path.is_file():
        try:
            hits = intelligence.lookup(path, query)
        except (sqlite3.Error, ModelError, OSError):
            pass  # Lexical search remains available without the sidecar.
    if cancelled and cancelled.is_set():
        return result()
    with closing(Store.reader(database)) as store:
        store.db.execute("BEGIN")
        library = Library(store)
        if project and project not in library.projects:
            return result("The selected project is no longer available.")
        sources = ask_retrieval.retrieve(library, question, project=project, since=since, until=until,
                                         history=history, semantic=hits)
    if not sources:
        return result("No matching evidence found. Try a different question or widen the filters.")
    if cancelled and cancelled.is_set():
        return result()
    try:
        claims = answer_model.answer(question, sources, history)
    except ModelError:
        return result("Local answer unavailable. Check Ollama and llama3.1:8b. Matching passages are below.", sources)
    if not claims:
        return result("I couldn't verify an answer from these passages.", sources)
    return result(sources=sources, claims=claims)
