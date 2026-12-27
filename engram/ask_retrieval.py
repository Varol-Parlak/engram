"""Shared excerpt and scope checks for Ask."""
import re
from urllib.parse import unquote

from .search import score
from .store import sensitive
from .threads import privileged, thread_key, thread_label, thread_title


_MAX_TEXT = 900
HISTORY_LIMIT = 32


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


def retrieve(library, question, *, project=None, since="", until="", semantic=(), excerpt_limit=_MAX_TEXT,
             queries=(), literals=(), scope="all", focus=None):
    """Retrieve using caller-supplied search variants without invoking a model."""
    from .fusion import Evidence
    from .query_planner import Plan

    if (not question.strip() or not _safe(question) or not library.store.ai_text(question)
            or (project and project not in library.projects)):
        return []
    plan = Plan((question, *queries), project, since, until, literals, scope, focus=focus)
    evidence = Evidence(library, plan)
    return evidence.select(list(evidence.ranked([semantic], excerpt_limit)), excerpt_limit)
