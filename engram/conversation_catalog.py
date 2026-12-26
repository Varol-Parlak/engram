"""Group imported conversations by provider and identity for transcript browsing."""

from dataclasses import dataclass
import re

from .threads import _ORIGIN, _PROVIDERS, _title, ordered_turns


ALL_PROVIDERS = "All providers"
PROVIDERS = tuple(_PROVIDERS.values())
_GEMINI = re.compile(r"gemini://(?:activity/[^/?#]+|[0-9a-f]{64})")


@dataclass
class _Conversation:
    provider: str
    title: str
    turns: list
    content: str
    activity: bool

    def matches(self, provider, terms):
        return ((provider == ALL_PROVIDERS or self.provider == provider)
                and all(term in self.content for term in terms))


def _catalog(store):
    # Load the latest kept revision for each source in one pass. The row order
    # gives a deterministic title when the same conversation was reimported.
    rows = store.db.execute("""
        SELECT r.id, r.source_id, r.origin, r.speaker, r.written, r.uncertain, r.body
        FROM revisions r
        WHERE r.speaker IN ('user', 'assistant')
          AND (r.origin GLOB 'chatgpt://conversation/*' OR r.origin GLOB 'claude://conversation/*'
               OR r.origin GLOB 'messages://conversation/*' OR r.origin GLOB 'gemini://*')
          AND r.rowid = (SELECT MAX(rowid) FROM revisions WHERE source_id = r.source_id)
        ORDER BY r.rowid DESC
    """)
    groups = {}
    for row in rows:
        parsed = _ORIGIN.fullmatch(row["origin"])
        if parsed:
            key = parsed["provider"], parsed["thread"]
            provider, title = _PROVIDERS[key[0]], _title(parsed) if parsed["title"] else ""
            number = int(parsed["turn"] or 0)
        elif _GEMINI.fullmatch(row["origin"]):
            key = "gemini", row["source_id"]
            provider, title = "Gemini", " ".join(row["body"].split())[:96]
            number = 1
        else:
            continue
        group = groups.setdefault(key, _Conversation(provider, title, [], "", parsed is None))
        group.title = group.title or title
        group.turns.append((number, row))

    for (scheme, _), group in groups.items():
        group.turns = ordered_turns(group.turns, scheme)
        if scheme == "gemini" and not group.activity:
            group.title = " ".join(group.turns[0][1]["body"].split())[:96]
        group.title = group.title or "Untitled conversation"
        group.content = "\n".join((group.title, group.provider, *(row["body"] for _, row in group.turns))).casefold()
    return dict(sorted(groups.items(), key=lambda pair: max(row["written"] for _, row in pair[1].turns),
                       reverse=True))
