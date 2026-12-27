"""Retrieve bounded, attributable local passages for Ask Engram."""

from collections import Counter, defaultdict
import re
from urllib.parse import unquote

from .dashboard import _dashboard_rows
from .intelligence import cards, search_results
from .search import fold, score
from .store import passages, sensitive
from .threads import adjacent_turns, eligible_turns, privileged, thread_key, thread_label, thread_title
from .vectors import CHUNK_SIZE


_MAX_TEXT = 900
_MAX_SOURCES = 12
HISTORY_LIMIT = 32
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?")
_IDENTIFIER = re.compile(r"\b[^\W_]+(?:_[^\W_]+)+\b")
_CONDITIONAL = re.compile(r"\b(?:if|unless|in case|eger|\w{2,}(?:irse|ursa|arsa|erse))\b")
_FILLER = frozenset("""
    a about an and are as at be been can could did do does for from had has have how i if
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
                   r"dedim|yazdim|sordum|karar verdim|sectim|onayladim)\b")
_ASSISTANT = re.compile(r"\b(?:assistant|asistan|chatgpt|claude|gemini|you (?:say|said|suggested))\b")
_CONFIRMATION = re.compile(
    r"\b(?:agree(?:d)?|yes|ok(?:ay)?|approved?|let['’]?s (?:go|do|use)|sounds good|"
    r"tamam|evet|olur|kullanalim|yapalim|onayliyorum|anlastik)\b"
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


def _revision_excerpt(row, passage, limit, query=""):
    """Expand inside one allowed segment, keeping Markdown introductions with their answers."""
    body = row["body"]
    limit = min(limit, 1400)
    if len(body) <= limit:
        return body
    start = body.find(passage, row["offset"])
    if start < 0 or len(passage) >= limit:
        return passage[:limit]
    end = start + len(passage)
    forward = passage.lstrip().startswith("#") or passage.rstrip().endswith((":", "?"))
    room = limit - len(passage)
    left = max(0, start - room // (4 if forward else 2))
    right = min(len(body), left + limit)
    left = max(0, right - limit)
    before, after = body[left:start], body[end:right]
    # Preserve a self-contained answer between two unrelated paragraphs. Do
    # not apply this rule to headings, lists, or the lead-in to a code block.
    if (not forward and passage.endswith((".", "!")) and "\n" not in passage
            and re.search(r"\n[ \t\r]*\n\s*$", before) and re.match(r"\s*\n[ \t\r]*\n", after)
            and not re.match(r"\s*(?:[-+*]|\d+[.)]|[`~]{3}|\|)", after)
            and not score(query, before) and not score(query, after)):
        return passage
    # Prefer full lines when snapping would only trim a small portion.
    if left and body[left - 1] != "\n":
        cut = body.find("\n", left, left + len(before) // 3)
        if cut != -1:
            left = cut + 1
    if right < len(body) and body[right] != "\n":
        cut = body.rfind("\n", right - len(after) // 3, right)
        if cut != -1:
            right = cut
    return body[left:right]


def _safe(text):
    return not sensitive(text) and not privileged(text)


def _revision_ok(row, since, until):
    day = row["written"][:10]
    return (row["speaker"] in {"user", "assistant", "reference"}
            and not row["warning"]
            and (not since or day >= since) and (not until or day <= until)
            and _safe(row["body"]))


def _git_reference(row):
    return row["speaker"] == "reference" and row["origin"].startswith("git://")


def _revision_label(library, row, snippet=""):
    if _git_reference(row):
        pid = row["root"].removeprefix("project:")
        project = library.projects.get(pid)
        reachable = library.store.get("observed-head:" + pid)
        old = reachable is not None and row["origin"].rsplit("/", 1)[1] not in reachable
        label = f"{project['name']} / Git commit" if project else "Git commit"
        return label + (" · Historical checkout" if old else "")
    origin = row["origin"]
    key = thread_key(origin)
    if not key:
        return unquote(origin)
    if key.startswith("gemini::"):
        return thread_label(origin) + (f" / {snippet}" if snippet else "")
    title = thread_title(origin)
    if title and library.store.ai_text(title):
        return thread_label(origin)
    return thread_label(re.sub(r"(/conversation/[^/?#]+)/[^/?#]+#", r"\1#", origin))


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


def _raw_rows(library, query, alt_query, project, since, until, semantic, broad, commits):
    if not commits:
        for terms in dict.fromkeys((query, alt_query)):
            if terms:
                yield from search_results(library, terms, project=project, since=since, until=until,
                                          semantic=semantic, limit=120)
                semantic = ()
    if broad or commits:
        yield from _browse(library, project, since, until, commits)


def _ranked_rows(library, *args):
    """Split before expanding context. No synthetic join can become a citation."""
    segments = {}
    seen = set()
    for row in _raw_rows(library, *args):
        if row.get("card"):
            continue
        rid = row["id"]
        if rid not in segments:
            segments[rid] = library.store.ai_segments(rid)
        left = row["offset"]
        right = left + len(row["passage"])
        if (rid, left, right) in seen:
            continue
        seen.add((rid, left, right))
        for start, body in segments[rid]:
            lo, hi = max(left, start) - start, min(right - start, len(body))
            if lo < hi and body[lo:hi].strip():
                yield dict(row, body=body, passage=body[lo:hi], offset=lo, revision_offset=start + lo)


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


def _exchange(store, source):
    """Prefer an acknowledgement and the proposal it addresses, then a question and answer."""
    def confirms(text):
        return len(text) < 240 and _CONFIRMATION.search(fold(text))

    user = source["speaker"] == "user"
    normal = None
    for turn in adjacent_turns(store, source["revision_id"]):
        if turn["paired"] and turn["direction"] == (1 if user else -1):
            normal = turn
        elif (turn["direction"] == (-1 if user else 1) and turn["speaker"] != source["speaker"]
              and confirms(source["text"] if user else turn["body"])):
            return turn
    return normal


def retrieve(library, question: str, *, project=None, since="", until="", history=(), semantic=(),
             excerpt_limit=_MAX_TEXT, followups=None, alt_query: str = "") -> list[dict]:
    """Return up to twelve source excerpts using current cards and saved revisions."""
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
    if not alt_query or not _safe(alt_query) or not store.ai_text(alt_query):
        alt_query = ""
    conditional = _CONDITIONAL.search(normalized) or _CONDITIONAL.search(fold(alt_query))
    alt_query = _terms(alt_query)
    window_terms = " ".join(filter(None, (query, alt_query)))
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
    identifiers = set(_IDENTIFIER.findall(normalized))
    idf = store.idf_weights(query)
    alt_idf = store.idf_weights(alt_query)

    def translated(text):
        return 0.9 * score(alt_query, text, idf=alt_idf) if alt_query else 0

    def match(text):
        current = score(current_terms, text, idf=idf) if current_terms else 0
        if future and any(word[:-1] in future for word in _future_forms(fold(text))):
            current += 1
        if identifiers:
            # FTS splits identifiers on underscores. Reward the intact spelling too.
            current += 1.5 * len(identifiers.intersection(_IDENTIFIER.findall(fold(text))))
        earlier = score(context, text, idf=idf) if context else 0
        return max(current + (min(1.25, earlier * 0.4) if current_terms else earlier), translated(text))

    usable_semantic = [hit for hit in semantic if hit[2] >= 0.46]
    vector_matches = {}
    vector_chunks = defaultdict(list)
    for key, offset, similarity in usable_semantic:
        if key.startswith("r:"):
            vector_chunks[key[2:]].append((offset, similarity))
        else:
            vector_matches[key] = max(similarity, vector_matches.get(key, 0))
    evidence = defaultdict(list)
    for kid, item in library.items.items():
        if project and item["project_id"] != project:
            continue
        for entry in item["evidence"]:
            evidence[entry["revision_id"]].append((kid, item, entry["quote"]))

    candidates = []
    threads = {}
    prompts = {}
    mentions = {}

    def in_scope(turn):
        return _revision_ok(turn, since, until) and (
            not project or turn["root"] == "project:" + project or turn["id"] in evidence)

    def label_for(row):
        key = threads[row["id"]] = thread_key(row["origin"])
        if key and key.startswith("gemini::") and key not in prompts:
            prompts[key] = next((" ".join(turn["body"].split())[:80] for turn in eligible_turns(store, key)
                                 if turn["speaker"] == "user" and in_scope(turn) and store.ai_text(turn["body"])), "")
        return _revision_label(library, row, prompts.get(key, ""))

    def project_mentions(row, label):
        key = threads[row["id"]]
        if key and key not in mentions:
            found = set()
            for turn in eligible_turns(store, key):
                title = thread_title(turn["origin"])
                text = turn["body"]
                if store.ai_text(title):
                    text += "\n" + title
                found.update(focus & _named_projects(library, fold(text)).keys())
                if found == focus:
                    break
            mentions[key] = found
        return mentions[key] if key else focus & _named_projects(library, fold(f"{label}\n{row['body']}")).keys()

    def allowed(source):
        proof = []
        if source["revision_id"] and not store.ai_text(source["text"]):
            for start, body in store.ai_segments(source["revision_id"]):
                if source["text"] in body:
                    pos = start + body.index(source["text"])
                    proof.append(dict(revision_id=source["revision_id"], quote=source["text"],
                                      start=pos, end=pos + len(source["text"])))
        return (source["text"] and _safe(source["text"]) and _safe(source["label"])
                and store.ai_text(source["label"]) and store.ai_text(source["text"], evidence=proof))

    def add(source, relevance, group):
        if allowed(source):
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
                topical_match = max(score(project_topic, body), translated(body))
                project_match = topical_match >= 0.8 or key in vector_matches
            else:
                topical_match = max(score(topical_terms, body), translated(body)) if named and topical_terms else matching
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
                add(_source(label, excerpt(body, window_terms, excerpt_limit), "project" if kind == "p" else "item",
                            project_id=pid, item_id=ident if kind == "i" else None), relevance, key)
            if kind == "i":
                for entry in library.items[ident]["evidence"]:
                    rid, quote = entry["revision_id"], entry["quote"]
                    row = library.store.db.execute(revision_query, (rid,)).fetchone()
                    if (row and _revision_ok(row, since, until)
                            and any(quote in text for _, text in store.ai_segments(rid))):
                        origin = label_for(row)
                        add(_source(f"{label} / {origin}", excerpt(quote, window_terms, excerpt_limit), row["speaker"],
                                    row["written"], rid, pid, ident),
                            relevance + 0.5 + (row["speaker"] == role), row["source_id"])

        search_project = project or (next(iter(focus)) if commits and len(focus) == 1 else None)
        for row in _ranked_rows(library, query, alt_query, search_project, since, until, usable_semantic, broad, commits):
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
            origin = label_for(row)
            focused = pid in focus
            if focus and pid not in focus:
                mentioned = project_mentions(row, origin)
                focused = bool(mentioned)
                # Follow-ups should not jump to a different explicitly bound project.
                if context and pid and not focused:
                    continue
                if pid is None and len(mentioned) == 1:
                    pid = next(iter(mentioned))
            passage = excerpt(row["passage"], window_terms, min(1400, excerpt_limit))
            matching = max(match(passage), 0.85 * match(f"{origin}\n{passage}"))
            start = row["revision_offset"]
            similarity = max((value for offset, value in vector_chunks[rid]
                              if offset < start + len(row["passage"]) and start < offset + CHUNK_SIZE), default=0)
            if matching < (0.35 if context and current_terms else 0.50) and not similarity and not (
                    broad and (not focus or focused)):
                continue
            if named and topical_terms and not similarity and not broad:
                topical_match = max(score(topical_terms, passage), score(topical_terms, origin), translated(passage))
                if topical_match < 0.50:
                    continue
            source_text = _revision_excerpt(row, passage, excerpt_limit, window_terms)
            associated_item = link[0] if link and link[2].strip() in source_text else None
            relevance = matching + 2 * similarity + (1.2 if focused else 0) + (row["speaker"] == role)
            # Conditions often survive translation better than subject terms.
            # Only boost already eligible passages, never retrieve on "if" alone.
            if conditional and _CONDITIONAL.search(fold(passage)):
                relevance += 1.0
            if associated_item in superseded:
                origin += " · Superseded decision"
            add(_source(origin, source_text, row["speaker"], row["written"], rid, pid, associated_item),
                relevance, row["source_id"])

    if recent:
        # A recent title-only hit should not displace dated evidence matching
        # the whole topic. Within comparably relevant results, prefer recency.
        threshold = max((entry[0] for entry in candidates), default=0) * 0.5
        candidates.sort(key=lambda entry: (entry[0] >= threshold, entry[1], entry[0]), reverse=True)
    else:
        candidates.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
    selected = []
    counts = Counter()
    thread_counts = Counter()
    seen = set()

    def select(group, source):
        thread = threads.get(source["revision_id"])
        key = source["speaker"], fold(" ".join(source["text"].split()))
        card = source["speaker"] in {"project", "item"}
        if (len(selected) >= _MAX_SOURCES or key in seen or counts[group] >= 2
                or (thread and thread_counts[thread] >= 4)
                or (card and not projects_overview and counts["cards"] >= 3)):
            return False
        if any(old["revision_id"] and old["revision_id"] == source["revision_id"]
               and (old["text"] in source["text"] or source["text"] in old["text"]) for old in selected):
            return False
        selected.append(source)
        seen.add(key)
        counts[group] += 1
        if thread:
            thread_counts[thread] += 1
        if card:
            counts["cards"] += 1
        return True

    for _, _, group, source in candidates:
        if len(selected) == _MAX_SOURCES:
            break
        if not select(group, source) or not threads.get(source["revision_id"]) or len(selected) == _MAX_SOURCES:
            continue
        turn = _exchange(store, source)
        if not turn or not in_scope(turn):
            continue
        rid = turn["id"]
        pair = _source(label_for(turn), excerpt(turn["body"], window_terms, min(1400, excerpt_limit)),
                       turn["speaker"], turn["written"], rid, source["project_id"])
        if allowed(pair) and select(turn["source_id"], pair):
            source["paired_revision_id"] = rid
            pair["paired_revision_id"] = source["revision_id"]
    return selected
