"""Retrieve bounded, attributable local passages for Ask Engram."""

from collections import Counter, defaultdict
import re
from urllib.parse import unquote

from .dashboard import _dashboard_rows
from .intelligence import cards, search_results
from .search import fold, score
from .store import passages, sensitive
from .threads import thread_label


_MAX_TEXT = 900
HISTORY_LIMIT = 32
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?")
_FILLER = frozenset("""
    a about an and are as at be been can could did do does for from had has have how i
    in is it its me my of on or our please say said show tell that the their them then
    there these they this those to us was we were what when where which who why will
    with would you your bir bu da de diye en hakkinda hangi icin ile ilgili kim mi
    misin mu nasil ne neden nerede nedir peki su ve veya zaman son sonuncu sonuncusu
    sonuncuyu sonuncusunu guncel latest recent recently newest last new yeni
    also any after else kac ben benim bunun bunlar bunlari bunlardan bununla onun onda
    orada buna ya bana dedim yazdim sordum sonra o ondan onlar
    whats whos wheres hows thats dont didnt doesnt cant wont isnt arent wasnt werent
    senin bizim sizin kendi kendim kendimin kimdir neresi nelerdir hangisi
    things thing some something anything everything stuff info information details
    detail overview summarize give know more much many few all other really just
    like got get sey seyler seyleri birsey bazi biraz bilgi bilgiler detay
    detaylar ozetle anlat bahset listele goster soyle ver var varmi olan tum
    butun hepsi diger
""".split())
_PROJECTS_QUERY = re.compile(r"\b(?:projects?|proje\w*)\b")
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
    r"|\b(?:that|those|them|it|its|this|bunun\w*|bunlar\w*|onun|onda|orada|buna)\b"
)
_USER = re.compile(r"\b(?:i (?:say|said|write|wrote|ask|asked|decide|decided|choose|chose|approve|approved)|"
                   r"my|ben|benim|dedim|yazdim|sordum|karar verdim|sectim|onayladim)\b")
_ASSISTANT = re.compile(r"\b(?:assistant|asistan|chatgpt|claude|gemini|you (?:say|said|suggested))\b")
_PRIVILEGED = re.compile(
    r"(?im)^\s*(?:[>#*\-]+\s*)?(?:system|developer|tool)(?:\s+(?:prompt|message|instructions?))?\s*:"
)


def _terms(text):
    words = _WORD.findall(fold(text))
    return " ".join(word for word in words if re.split(r"['’]", word, maxsplit=1)[0] not in _FILLER)


def _future_forms(text):
    # Turkish suffixes soften the final k of the future participle to ğ
    # (e.g. gelecek / geleceği). Preserve this tense signal in Ask ranking.
    return set(re.findall(r"\b(\w{2,}?(?:acak|ecek|acag|eceg))\w*\b", text))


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


def excerpt(text, query, limit=_MAX_TEXT):
    """Choose a contiguous extract and keep its wording available for citations."""
    if len(text) <= limit:
        return text
    if not query:
        return text[:limit]
    stride = max(1, limit // 2)
    starts = range(0, len(text) - stride, stride)
    return max((text[start:start + limit] for start in starts), key=lambda part: score(query, part))


def _revision_excerpt(row, passage, limit):
    body = row["body"]
    if len(body) <= min(limit, max(_MAX_TEXT, len(passage) + 360)):
        return body
    # Keep nearby qualifiers and attribution around a short matching line.
    start = body.find(passage, row["offset"])
    if start < 0 or len(passage) >= limit:
        return passage
    padding = min(180, (limit - len(passage)) // 2)
    end = start + len(passage)
    before = body[max(0, start - padding):start].rsplit("\n\n", 1)[-1]
    after = body[end:end + padding].split("\n\n", 1)[0]
    return before + passage + after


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
        pid = row["root"].removeprefix("project:")
        project = library.projects.get(pid)
        reachable = library.store.get("observed-head:" + pid)
        old = reachable is not None and row["origin"].rsplit("/", 1)[1] not in reachable
        label = f"{project['name']} / Git commit" if project else "Git commit"
        return label + (" · Historical checkout" if old else "")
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


def _raw_rows(library, query, project, since, until, semantic, broad, commits):
    if query and not commits:
        yield from search_results(library, query, project=project, since=since, until=until,
                                  semantic=semantic, limit=120)
    if broad or commits:
        yield from _browse(library, project, since, until, commits)


def _ranked_rows(library, *args):
    """Split before expanding context. No synthetic join can become a citation."""
    segments = {}
    for row in _raw_rows(library, *args):
        if row.get("card"):
            continue
        rid = row["id"]
        if rid not in segments:
            segments[rid] = library.store.ai_segments(rid)
        left = row["offset"]
        right = left + len(row["passage"])
        for start, body in segments[rid]:
            lo, hi = max(left, start) - start, min(right - start, len(body))
            if lo < hi and body[lo:hi].strip():
                yield dict(row, body=body, passage=body[lo:hi], offset=lo)


def _topic(text, has_range=False):
    dated = _DATE_PHRASE.search(text)
    recent = bool(dated or _RECENT.search(text))
    content = _DATE_PHRASE.sub("", text) if dated else text
    return _terms(_ACTIVITY.sub("", content) if recent or has_range else content), recent


def is_followup(question):
    normalized = fold(question).strip()
    return bool(_FOLLOWUP.search(normalized) or not _topic(normalized)[0])


def followup_questions(question, history):
    """Find the topic-setting question and recent refinements in a follow-up chain."""
    if not is_followup(question):
        return ()
    refinements = []
    for turn in reversed(tuple(history)[-HISTORY_LIMIT:]):
        previous = _question_from(turn)
        if not previous or not _safe(previous):
            continue
        if not is_followup(previous):
            return previous, *reversed(refinements)
        if len(refinements) < 2 and _topic(fold(previous))[0]:
            refinements.append(previous)
    return tuple(reversed(refinements))


def retrieve(library, question: str, *, project=None, since="", until="", history=(), semantic=(),
             excerpt_limit=_MAX_TEXT, followups=None) -> list[dict]:
    """Return up to ten source excerpts using current cards and saved revisions."""
    normalized = fold(question).strip()
    store = library.store
    if not normalized or not _safe(question) or not store.ai_text(question) or (project and project not in library.projects):
        return []

    has_range = bool(since or until)
    commits = bool(_COMMITS.search(normalized))
    current_terms, recent = _topic(_COMMITS.sub("", normalized) if commits else normalized, has_range)
    named = _named_projects(library, normalized)
    context = ""
    if not named:
        context_parts = []
        if followups is None:
            followups = followup_questions(question, history)
        for previous in reversed(followups):
            previous = fold(previous)
            earlier_projects = _named_projects(library, previous)
            if earlier_projects and project and project not in earlier_projects:
                break
            if earlier_projects and named and earlier_projects.keys() != named.keys():
                break
            named = named or earlier_projects
            previous_commits = bool(_COMMITS.search(previous))
            terms, _ = _topic(_COMMITS.sub("", previous), has_range or recent)
            if terms:
                context_parts.append(terms)
            commits = commits or (not current_terms and previous_commits)
        context = " ".join(context_parts)

    focus = {project} if project else set(named)
    query = " ".join(filter(None, (current_terms, context)))
    role = "assistant" if _ASSISTANT.search(normalized) else "user" if _USER.search(normalized) else ""
    # A bare project name or recency request can use scoped revisions whose text
    # never repeats the project name.
    topic = query
    for name in named.values():
        topic = re.sub(rf"(?<!\w){re.escape(fold(name))}(?:['’][^\W_]+)?(?!\w)", "", topic)
    if named:
        topic = _PROJECTS_QUERY.sub("", topic)
    topical_terms = _terms(topic)
    broad = ((recent or has_range or commits) and not query) or bool(focus and not topical_terms)
    projects_query = bool(not focus and not commits and _PROJECTS_QUERY.search(normalized))
    project_topic = _terms(_PROJECTS_QUERY.sub("", current_terms)) if projects_query else ""
    projects_overview = bool(projects_query and not project_topic and not context and not since and not until)

    future = {word[:-1] for word in _future_forms(current_terms)}

    def match(text):
        current = score(current_terms, text) if current_terms else 0
        if future and any(word[:-1] in future for word in _future_forms(fold(text))):
            current += 1
        earlier = score(context, text) if context else 0
        return current + (min(1.25, earlier * 0.4) if current_terms else earlier)

    semantic = tuple(semantic)
    usable_semantic = [hit for hit in semantic if hit[2] >= 0.56]
    vector_matches = {}
    for key, _, similarity in usable_semantic:
        vector_matches[key] = max(similarity, vector_matches.get(key, 0))
    evidence = defaultdict(list)
    for kid, item in library.items.items():
        if project and item["project_id"] != project:
            continue
        for entry in item["evidence"]:
            evidence[entry["revision_id"]].append((kid, item, entry["quote"]))

    candidates = []

    def add(source, relevance, group):
        proof = []
        if source["revision_id"] and not store.ai_text(source["text"]):
            for start, body in store.ai_segments(source["revision_id"]):
                if source["text"] in body:
                    pos = start + body.index(source["text"])
                    proof.append(dict(revision_id=source["revision_id"], quote=source["text"],
                                      start=pos, end=pos + len(source["text"])))
        if (source["text"] and _safe(source["label"]) and store.ai_text(source["label"])
                and store.ai_text(source["text"], evidence=proof)):
            candidates.append((relevance, source["written"], group, source))

    revision_query = """SELECT r.*,s.path,s.root,s.deleted FROM revisions r
                        JOIN sources s ON s.id=r.source_id WHERE r.id=?"""
    related = {}
    superseded = {r["target_id"] for r in library.relationships.values()
                  if r["type"] == "supersedes" and library.safe_relation(r)}
    card_rows = list(cards(library))
    skip_normal = False
    if projects_overview:
        dashboard_rows, _, _ = _dashboard_rows(library)
        ordered_projects = [(pid, stamp.date().isoformat() if stamp else "") for pid, _, stamp in dashboard_rows]
        seen_pids = {pid for pid, _ in ordered_projects}
        for pid in library.projects:
            if pid not in seen_pids:
                ordered_projects.append((pid, ""))
        project_cards = {pid: (key, title, body) for key, title, pid, body in card_rows if key.startswith("p:")}
        for offset, (pid, written) in enumerate(ordered_projects):
            if pid not in project_cards:
                continue
            key, title, body = project_cards[pid]
            if not _safe(body):
                continue
            desc = library.projects[pid].get("description", "").strip()
            has_desc = bool(desc and not desc.startswith("GitHub ·"))
            relevance = (10.0 if has_desc else 5.0) - offset * 0.01
            add(_source(f"Project / {title}", excerpt(body, "", excerpt_limit), "project", written, project_id=pid),
                relevance, key)
        skip_normal = bool(candidates)
    if not skip_normal:
        for key, title, pid, body in card_rows:
            if not key.startswith("i:") or (project and pid != project) or not store.ai_text(body):
                continue
            if match(body) < 0.8 and key not in vector_matches:
                continue
            ident = key[2:]
            for edge, other in library.neighbors(ident):
                related[other["id"]] = edge["type"]
        for key, title, pid, body in card_rows:
            if commits or (project and pid != project) or (context and focus and pid not in focus) or not _safe(body):
                continue
            kind, ident = key.split(":", 1)
            matching = match(body)
            direct = (kind == "p" and pid in focus) or bool(
                re.search(rf"(?<!\w){re.escape(fold(title))}(?!\w)", normalized)
            )
            project_match = False
            if kind == "p" and projects_query and project_topic:
                topical_match = score(project_topic, body)
                project_match = topical_match >= 0.8 or key in vector_matches
            else:
                topical_match = score(topical_terms, body) if named and topical_terms else matching
            if kind == "p" and (topical_terms or (projects_query and project_topic)) and topical_match < 0.8 and key not in vector_matches:
                continue
            if not (topical_match >= 0.8 or direct or (pid in focus and broad) or key in vector_matches or ident in related):
                continue
            title_boost = 3 if direct and (kind == "i" or not topical_terms) else (3 if project_match else 0)
            relevance = matching + title_boost + (0.8 if pid in focus else 0) + vector_matches.get(key, 0)
            label = ("Project" if kind == "p" else "Item") + " / " + title
            if kind == "i":
                item = library.items[ident]
                state = "superseded" if ident in superseded else item["state"]
                label += f" · {item['kind']} · {state}"
                if item.get("assessment") == "likely_complete":
                    label += " · Likely complete (unverified)"
                if ident in related:
                    label += " · " + related[ident]
                    relevance += 1
            if not since and not until and not (recent and not current_terms and not direct):
                add(_source(label, excerpt(body, query, excerpt_limit), "project" if kind == "p" else "item",
                            project_id=pid, item_id=ident if kind == "i" else None), relevance, key)
            if kind == "i":
                for entry in library.items[ident]["evidence"]:
                    rid, quote = entry["revision_id"], entry["quote"]
                    row = library.store.db.execute(revision_query, (rid,)).fetchone()
                    if (row and _revision_ok(row, since, until)
                            and any(quote in text for _, text in store.ai_segments(rid))):
                        origin = _revision_label(library, row)
                        add(_source(f"{label} / {origin}", excerpt(quote, query, excerpt_limit), row["speaker"],
                                    row["written"], rid, pid, ident),
                            relevance + 0.5 + (row["speaker"] == role), row["source_id"])

        search_project = project or (next(iter(focus)) if (broad or commits) and len(focus) == 1 else None)
        for row in _ranked_rows(library, query, search_project, since, until, usable_semantic, broad, commits):
            if row.get("card"):
                continue
            rid = row["id"]
            if not _revision_ok(row, since, until):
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
            passage = excerpt(row["passage"], query, excerpt_limit)
            matching = max(match(passage), 0.75 * match(origin))
            similarity = vector_matches.get("r:" + rid, 0)
            if matching < (0.35 if context and current_terms else 0.75) and not similarity and not broad:
                continue
            if named and topical_terms and not similarity and not broad:
                topical_match = max(score(topical_terms, passage), score(topical_terms, origin))
                if topical_match < 0.75:
                    continue
            source_text = _revision_excerpt(row, passage, excerpt_limit)
            associated_item = link[0] if link and link[2].strip() in source_text else None
            relevance = matching + 2 * similarity + (1 if pid in focus else 0) + (row["speaker"] == role)
            if role and row["speaker"] != role:
                relevance *= 0.6
            if associated_item in superseded:
                origin += " · Superseded decision"
            add(_source(origin, source_text, row["speaker"], row["written"], rid, pid, associated_item),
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
