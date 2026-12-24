"""Literal passage parsing and the historical rules benchmark. Never an AI fallback."""

import re
import unicodedata


_SENTENCE_BREAK = re.compile(r"(?<=[.!?…])\s+")
_CHECKBOX = re.compile(r"^[-*+]\s+\[([ xX])\]\s+(.+)")
_LABEL = re.compile(r"^(todo|done|decision|idea|note|gorev|karar|fikir|not)\s*:\s*\S")
_REPORTED = re.compile(
    r"(?i)^\s*(?:[-*+]\s+)?\**(?:assistant|asistan|chatgpt|gemini|ai)\**\s*:"
)
_QUOTED = re.compile(
    r'''"[^"]*"|“[^”]*”|«[^»]*»|(?<!\w)['‘’][^'‘’]*['‘’]|`[^`]*`|~~[^~]+~~'''
)
_ATTRIBUTED = re.compile(
    r"\b(?:assistant|ai|chatgpt|gemini|asistan)\s+(?:said|wrote|suggested|recommended|onermis|onerdi|dedi)\b"
)
_TENTATIVE = re.compile(
    r"\b(?:maybe|perhaps|possibly|probably|what if|could (?:i|we)|we could|i could|should (?:i|we)|"
    r"i might|we might|i(?:'d| would) like to|i want to|i hope|nice to|good idea to|"
    r"thinking about|considering|not sure|belki|acaba|guzel olur|iyi olur|istiyorum|"
    r"olabilir|dusunuyorum|miyim|miyiz)\b"
)
_CONDITIONAL = re.compile(r"\b(?:if|unless|eger|sartiyla)\b")
_NEGATIVE = re.compile(
    r"\b(?:never|cannot|can't|won't|don't|didn't|haven't|shouldn't|no need to|"
    r"will not|decided not to|istemiyorum|yapmayacagim|eklemeyecegim|yapmadim|ertelemeyelim)\b"
)
_POSTPONED = re.compile(
    r"\b(?:postpone(?:d)?|defer(?:red)?|put .+ off|shelv(?:e|ed)|leave .+ for later|"
    r"erteleyelim|erteledim|erteledik|ertelendi|ertelemek|erteliyorum|erteleyecegim|"
    r"sonraya birak(?:alim|tim|tik)|simdilik beklesin|daha sonra yap(?:alim|acagim))\b"
)
_DECIDED = re.compile(
    r"\b(?:i decided|we decided|we agreed|settled on|karar verdim|karar verdik|"
    r"kararlastirdik)\b"
)
_DECISION_START = re.compile(r"^(?:decided (?:to|on|that)|agreed (?:to|on|that))\b")
_POLICY_DECISION = re.compile(
    r"\b(?:istege bagli|zorunlu|varsayilan|oldugu gibi|degismeden) kalacak[.!…]*$"
)
_CHANGED_MIND = re.compile(r"^vazgecti(?:m|k)[,;]\s+.+\b\w+(?:acag|eceg)(?:im|iz)[.!…]*$")
_QUESTION_IDEA = re.compile(
    r"\b(?:(?:ac|artir|azalt|birak|degistir|dene|ekle|goster|kaldir|koy|kullan|"
    r"sakla|sec|tut|ver|yap)(?:sak|sek)|nasil olur)\s*\?$"
)
_DIRECTIVE_PREFIX = re.compile(r"^(?:for [^,:]+,|[^:]+?(?::|\s+[—–-]))\s*")
_ENGLISH_DIRECTIVE = re.compile(
    r"^(?:please\s+)?(?:add|adjust|benchmark|change|check|compare|create|enable|export|fix|"
    r"implement|move|remove|rename|replace|review|run|test|try|update|verify)\s+\w"
)
_TURKISH_DIRECTIVE = re.compile(
    r"\w.+\s+(?:ac|ayarla|degistir|dene|duzelt|ekle|guncelle|incele|kaldir|"
    r"kaydet|kontrol et|test et|uygula)[.!…]*$"
)
_DONE = re.compile(
    r"\b(?:(?:i|we) (?:finished|completed|shipped|added|fixed)|"
    r"tamamladim|tamamladik|bitirdim|bitirdik|ekledim|ekledik|duzelttim)\b"
)
_OPEN = re.compile(
    r"\b(?:i(?:'ll| will)|we(?:'ll| will)|i need to|we need to|i have to|we have to|"
    r"yapacagim|ekleyecegim|bitirecegim|yapmam gerekiyor|eklemem gerekiyor)\b"
)
_VOICE_COMMANDS = re.compile(r"\b(?:voice commands?|voice control|sesli komut\w*)\b")
_GAMES = re.compile(r"\b(?:games?|gaming|oyun\w*)\b")
_SUBTITLES = re.compile(r"\b(?:subtitles?|captions?|alt\s?yazi\w*)\b")
_LABEL_STATES = {
    "todo": ("task", "open"),
    "done": ("task", "done"),
    "decision": ("decision", "decided"),
    "idea": ("idea", "suggested"),
    "note": ("note", "mentioned"),
    "gorev": ("task", "open"),
    "karar": ("decision", "decided"),
    "fikir": ("idea", "suggested"),
    "not": ("note", "mentioned"),
}


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return text.replace("ı", "i").replace("’", "'")


def _passages(text: str):
    fence = None
    for line in text.splitlines():
        line = line.strip()
        marker = re.match(r"`{3,}|~{3,}", line)
        if marker:
            if fence is None:
                fence = marker[0]
            elif marker[0].startswith(fence) and not line[marker.end():].strip():
                fence = None
            continue
        if fence or not line or line.startswith((">", "#")) or _REPORTED.match(line):
            continue
        # Keep each quote intact so a sentence inside it cannot become a directive.
        masked = _QUOTED.sub(lambda match: "_" * len(match[0]), line)
        start = 0
        for boundary in _SENTENCE_BREAK.finditer(masked):
            passage = line[start:boundary.start()]
            if not _REPORTED.match(passage):
                yield passage
            start = boundary.end()
        if not _REPORTED.match(line[start:]):
            yield line[start:]


def _classification(text: str, body: str, has_topic: bool) -> tuple[str, str] | None:
    if _NEGATIVE.search(text):
        return None
    if (_TENTATIVE.search(text) and (has_topic or not text.endswith("?"))) or _QUESTION_IDEA.search(text):
        return "idea", "suggested"
    if text.endswith("?") or _CONDITIONAL.search(text):
        return None
    if _POSTPONED.search(text):
        return "task", "postponed"
    if (_DECIDED.search(text) or _DECISION_START.match(body) or _CHANGED_MIND.match(body)
            or (has_topic and _POLICY_DECISION.search(body))):
        return "decision", "decided"
    checkbox = _CHECKBOX.match(text)
    if checkbox and has_topic:
        return "task", "done" if checkbox[1] == "x" else "open"
    label = _LABEL.match(text)
    if label:
        return _LABEL_STATES[label[1]]
    if _DONE.search(text):
        return "task", "done"
    if (_OPEN.search(text) or _ENGLISH_DIRECTIVE.match(body)
            or (has_topic and _TURKISH_DIRECTIVE.fullmatch(body))):
        return "task", "open"
    if has_topic:
        return "note", "mentioned"
    return None


def propose(text: str, projects: list[dict]) -> list[dict]:
    """Return reviewable proposals with literal evidence from a source note."""
    aliases = []
    for project in projects:
        for name in [project["name"], *project["aliases"]]:
            alias = _normalize(name.strip())
            if alias:
                pattern = re.compile(rf"(?<!\w){re.escape(alias)}(?!\w)")
                aliases.append((pattern, project["id"]))

    proposals = []
    for quote in _passages(text):
        visible = _QUOTED.sub(" ", quote)
        normalized = _normalize(visible).strip()
        if not normalized or _ATTRIBUTED.search(normalized):
            continue
        matches = {project_id for pattern, project_id in aliases if pattern.search(normalized)}
        titles = []
        if _VOICE_COMMANDS.search(normalized):
            titles.append("Voice commands")
        if _GAMES.search(normalized) and _SUBTITLES.search(normalized):
            titles.append("Game subtitles")
        if len(titles) > 1:
            # Multiple topics in one passage leave the scope of intent unclear.
            continue
        title = titles[0] if titles else None
        prefix = _DIRECTIVE_PREFIX.match(normalized)
        body = normalized
        if prefix and any(pattern.search(prefix[0]) for pattern, _ in aliases):
            body = normalized[prefix.end():]
            if not re.search(r"\w", body):
                continue
        classification = _classification(normalized, body, bool(title or matches))
        if classification is None:
            continue
        kind, state = classification
        if title is None:
            checkbox = _CHECKBOX.match(quote)
            label = _LABEL.match(normalized)
            if checkbox:
                title = checkbox[2]
            elif label:
                title = quote.partition(":")[2]
            else:
                title = quote
            title = title.strip().rstrip(".!…")
        if title:
            proposals.append({
                "title": title,
                "kind": kind,
                "state": state,
                "quote": quote,
                "project_id": next(iter(matches)) if len(matches) == 1 else None,
            })
    return proposals
