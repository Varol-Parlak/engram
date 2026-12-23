"""Retrieve bounded, attributable local passages for Ask Engram."""

from collections import Counter, defaultdict
import re
from urllib.parse import unquote

from .intelligence import cards, search_results
from .search import fold, score
from .store import passages, sensitive
from .threads import thread_label


_MAX_TEXT = 900
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?")
_FILLER = frozenset("""
    a about an and are as at be been can could did do does for from had has have how i
    in is it its me my of on or our please say said show tell that the their them then
    there these they this those to us was we were what when where which who why will
    with would you your bir bu da de diye en hakkinda hangi icin ile ilgili kim mi
    misin mu nasil ne neden nerede nedir peki su ve veya zaman son sonuncu sonuncusu
    sonuncuyu sonuncusunu guncel latest recent recently newest last new yeni
    also any ben bunun bunlar onun onda orada buna ya bana dedim yazdim sordum
""".split())
_RECENT = re.compile(
    r"\b(?:latest|recent(?:ly)?|newest|last|new|son|sonuncu\w*|guncel|en yeni|yeni)\b"
)
_DATE_PHRASE = re.compile(
    r"\b(?:past|last|previous|son|gecen)\s+(?:(?:\d{1,3}|one|two|three|six|twelve|"
    r"bir|iki|uc|alti|on iki)\s+)?(?:days?|weeks?|months?|years?|gun|hafta|ay|yil)"
    r"(?:da|de|dir|dur)?\b"
)
_ACTIVITY = re.compile(
    r"\b(?:over|changed|changes|happened|working|worked|work|updates?|updated|"
    r"degis\w*|neler|yaptim|yapildi|oldu|calistim|gelismeler|wrote|written|yazdim)\b"
)
_COMMITS = re.compile(
    r"\b(?:git\s+(?:history|log|activity|commits?)|commits?\b(?!\s+to\b)|commitler\w*)\b"
)
_FOLLOWUP = re.compile(
    r"^(?:and|also|what about|how about|peki|ya)\b"
    r"|\b(?:that|those|them|it|this|bunun|bunlar|onun|onda|orada|buna)\b"
)
_USER = re.compile(r"\b(?:i (?:say|said|write|wrote|ask|asked|decide|decided)|my|ben|dedim|yazdim|sordum)\b")
_ASSISTANT = re.compile(r"\b(?:assistant|asistan|chatgpt|claude|gemini|you (?:say|said|suggested))\b")
_PRIVILEGED = re.compile(
    r"(?im)^\s*(?:[>#*\-]+\s*)?(?:system|developer|tool)(?:\s+(?:prompt|message|instructions?))?\s*:"
)


def _terms(text):
    words = _WORD.findall(fold(text))
    return " ".join(word for word in words if re.split(r"['’]", word, maxsplit=1)[0] not in _FILLER)


def _question_from(turn):
    if isinstance(turn, str):
        return turn
    if isinstance(turn, dict) and turn.get("role", "user") == "user":
        return turn.get("question", turn.get("content", ""))
    if isinstance(turn, (tuple, list)) and turn and isinstance(turn[0], str):
        return turn[0]
    return ""


def _named_projects(library, text):
    names = {}
    for pid, record in library.projects.items():
        for name in (record["name"], *record["aliases"]):
            normalized = fold(name).strip()
            if normalized and re.search(rf"(?<!\w){re.escape(normalized)}(?!\w)", text):
                names[pid] = name
                break
    return names


def _source(label, text, speaker, written="", revision_id=None, project_id=None, item_id=None):
    return dict(label=label, text=text.strip(), speaker=speaker, written=written,
                revision_id=revision_id, project_id=project_id, item_id=item_id)


def _excerpt(text, query):
    if len(text) <= _MAX_TEXT:
        return text
    stride = _MAX_TEXT // 2
    starts = range(0, len(text), stride)
    return max((text[start:start + _MAX_TEXT] for start in starts),
               key=lambda part: score(query, part) if query else 0)


def _safe(text):
    return not sensitive(text) and not _PRIVILEGED.search(text)


def _revision_ok(row, since, until):
    day = row["written"][:10]
    return (row["speaker"] in {"user", "assistant", "reference"}
            and not row["warning"]
            and (not since or day >= since) and (not until or day <= until)
            and _safe(row["body"]))


def _git_reference(row):
    return row["speaker"] == "reference" and row["origin"].startswith("git://")


def _revision_label(library, row):
    if _git_reference(row):
        project = library.projects.get(row["root"].removeprefix("project:"))
        return f"{project['name']} / Git commit" if project else "Git commit"
    return unquote(thread_label(row["origin"]))


def _browse(library, project, since, until, commits):
    linked = {entry["revision_id"] for item in library.items.values()
              if item["project_id"] == project for entry in item["evidence"]}
    counts = Counter()
    total = 0
    for row in library.store.db.execute("""
        SELECT r.*,s.root FROM revisions r JOIN sources s ON s.id=r.source_id
        ORDER BY r.written DESC,r.rowid DESC
    """):
        group = row["source_id"]
        if (counts[group] >= 2 or (commits and not _git_reference(row))
                or (project and row["root"] != f"project:{project}" and (commits or row["id"] not in linked))
                or not _revision_ok(row, since, until)):
            continue
        for offset, passage in passages(row["body"]):
            yield dict(row, offset=offset, passage=passage)
            counts[group] += 1
            total += 1
            if total >= 120:
                return
            if counts[group] >= 2:
                break


def _ranked_rows(library, query, project, since, until, semantic, broad, commits):
    if query and not commits:
        yield from search_results(library, query, project=project, since=since, until=until,
                                  semantic=semantic, limit=120)
    if broad or commits:
        yield from _browse(library, project, since, until, commits)


def _topic(text, has_range=False):
    dated = _DATE_PHRASE.search(text)
    recent = bool(dated or _RECENT.search(text))
    content = _DATE_PHRASE.sub("", text) if dated else text
    return _terms(_ACTIVITY.sub("", content) if recent or has_range else content), recent


def is_followup(question):
    normalized = fold(question).strip()
    return bool(_FOLLOWUP.search(normalized) or not _topic(normalized)[0])


def retrieve(library, question: str, *, project=None, since="", until="", history=(), semantic=()) -> list[dict]:
    """Return up to ten source excerpts using current cards and saved revisions."""
    normalized = fold(question).strip()
    if not normalized or not _safe(question) or (project and project not in library.projects):
        return []

    has_range = bool(since or until)
    commits = bool(_COMMITS.search(normalized))
    current_terms, recent = _topic(_COMMITS.sub("", normalized) if commits else normalized, has_range)
    named = _named_projects(library, normalized)
    context = ""
    if not named and (_FOLLOWUP.search(normalized) or not current_terms or _RECENT.search(normalized)):
        for turn in reversed(tuple(history)[-4:]):
            previous = _question_from(turn)
            if previous and _safe(previous):
                previous = fold(previous)
                previous_commits = bool(_COMMITS.search(previous))
                context, _ = _topic(_COMMITS.sub("", previous), has_range or recent)
                named = _named_projects(library, previous)
                if context or named or previous_commits:
                    commits = commits or (not current_terms and previous_commits)
                    break

    focus = {project} if project else set(named)
    query = " ".join(filter(None, (current_terms, context)))
    role = "assistant" if _ASSISTANT.search(normalized) else "user" if _USER.search(normalized) else ""
    # A bare project name or recency request can use scoped revisions whose text
    # never repeats the project name.
    topic = query
    for name in named.values():
        topic = re.sub(rf"(?<!\w){re.escape(fold(name))}(?:['’][^\W_]+)?(?!\w)", "", topic)
    topical_terms = _terms(topic)
    broad = ((recent or has_range or commits) and not query) or bool(focus and not topical_terms)

    semantic = tuple(semantic)
    vector_matches = {
        key: similarity for key, _, similarity in semantic if similarity >= 0.56
    }
    usable_semantic = [hit for hit in semantic if hit[2] >= 0.56]
    evidence = defaultdict(list)
    for kid, item in library.items.items():
        if project and item["project_id"] != project:
            continue
        for entry in item["evidence"]:
            evidence[entry["revision_id"]].append((kid, item, entry["quote"]))

    candidates = []
    revision_safety = {}

    def add(source, relevance, group):
        if source["text"] and _safe(source["label"]):
            candidates.append((relevance, source["written"], group, source))

    revision_query = """SELECT r.*,s.path,s.root,s.deleted FROM revisions r
                        JOIN sources s ON s.id=r.source_id WHERE r.id=?"""
    for key, title, pid, body in cards(library):
        if commits or (project and pid != project) or (context and focus and pid not in focus) or not _safe(body):
            continue
        kind, ident = key.split(":", 1)
        matching = score(query, body) if query else 0
        direct = (kind == "p" and pid in focus) or bool(
            re.search(rf"(?<!\w){re.escape(fold(title))}(?!\w)", normalized)
        )
        topical_match = score(topical_terms, body) if named and topical_terms else matching
        if not (topical_match >= 0.8 or direct or (pid in focus and broad) or key in vector_matches):
            continue
        relevance = matching + 3 * direct + (0.8 if pid in focus else 0) + vector_matches.get(key, 0)
        label = ("Project" if kind == "p" else "Item") + " / " + title
        if not since and not until and not (recent and not current_terms and not direct):
            add(_source(label, _excerpt(body, query), "project" if kind == "p" else "item",
                        project_id=pid, item_id=ident if kind == "i" else None), relevance, key)
        if kind == "i":
            for entry in library.items[ident]["evidence"]:
                rid, quote = entry["revision_id"], entry["quote"]
                row = library.store.db.execute(revision_query, (rid,)).fetchone()
                if row and _revision_ok(row, since, until) and quote in row["body"]:
                    origin = _revision_label(library, row)
                    add(_source(f"{label} / {origin}", _excerpt(quote, query), row["speaker"],
                                row["written"], rid, pid, ident),
                        relevance + 0.5 + (row["speaker"] == role), row["source_id"])

    search_project = project or (next(iter(focus)) if (broad or commits) and len(focus) == 1 else None)
    for row in _ranked_rows(library, query, search_project, since, until, usable_semantic, broad, commits):
        if row.get("card"):
            continue
        rid = row["id"]
        if rid not in revision_safety:
            revision_safety[rid] = _revision_ok(row, since, until)
        if not revision_safety[rid]:
            continue
        links = evidence.get(rid, [])
        link = max(links, key=lambda entry: (
            entry[1]["project_id"] in focus, score(query, entry[2]) if query else 0
        ), default=None)
        root = row["root"]
        pid = root.removeprefix("project:") if root.startswith("project:") else None
        if pid not in library.projects:
            pid = link[1]["project_id"] if link else None
        if project:
            pid = project
        origin = _revision_label(library, row)
        if focus and pid not in focus:
            mentioned = focus & _named_projects(library, fold(f"{origin}\n{row['body']}")).keys()
            if not mentioned or (pid and context):
                continue
            if pid is None and len(mentioned) == 1:
                pid = next(iter(mentioned))
        passage = _excerpt(row["passage"], query)
        matching = max(score(query, passage), 0.75 * score(query, origin)) if query else 0
        similarity = vector_matches.get("r:" + rid, 0)
        if matching < 0.75 and not similarity and not broad:
            continue
        if named and topical_terms and not similarity and not broad:
            topical_match = max(score(topical_terms, passage), score(topical_terms, origin))
            if topical_match < 0.75:
                continue
        excerpt = passage
        if len(row["body"]) <= _MAX_TEXT:
            excerpt = row["body"]
        associated_item = link[0] if link and link[2].strip() in excerpt else None
        relevance = matching + 2 * similarity + (1 if pid in focus else 0) + (row["speaker"] == role)
        if role and row["speaker"] != role:
            relevance *= 0.6
        add(_source(origin, excerpt, row["speaker"], row["written"], rid, pid, associated_item),
            relevance, row["source_id"])

    if recent:
        candidates.sort(key=lambda entry: (bool(entry[1]), entry[1], entry[0]), reverse=True)
    else:
        candidates.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
    selected = []
    counts = Counter()
    seen = set()
    for _, _, group, source in candidates:
        key = source["speaker"], fold(" ".join(source["text"].split()))
        if key in seen or counts[group] >= 2:
            continue
        if any(old["revision_id"] and old["revision_id"] == source["revision_id"]
               and (old["text"] in source["text"] or source["text"] in old["text"]) for old in selected):
            continue
        selected.append(source)
        seen.add(key)
        counts[group] += 1
        if len(selected) == 10:
            break
    return selected

