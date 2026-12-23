"""Explain possible relationships between two chronological, user-authored facts."""

from dataclasses import dataclass
import re

from .interpret import (
    _CONDITIONAL, _DECIDED, _DECISION_START, _POLICY_DECISION, _POSTPONED,
    _QUESTION_IDEA, _TENTATIVE,
)
from .search import _STOP_WORDS, _concept_forms, _concepts, _tokens, fold


_GENERIC = frozenset("""
    add adding app build change check current decision decided do done feature first fix
    future idea implement important keep later make need new next note now plan priority
    project progress put remove review set start status task thing time update use want work
    ac artik birak degistir degerlendir duzenle duzelt ekle fikir gorev guncelle
    durum ilerleme is karar kaldir koy kullan not oncelik once onemli plan proje simdi sonra
    sey yeni zaman
""".split())
_GENERIC_CONCEPTS = {
    concept
    for word in ("text", "previous", "sample", "date", "switch", "exclude", "erase")
    for concept in _concepts(({word},))
}
_GENERIC_ENDING = re.compile(
    r"\b(?:yap|ekle|kullan|sec|kal|kaldir|birak|erte|oncelik|karar|ol)"
    r"(?:sin|sun|dim|dik|tim|tik|dimiz|m[ae]\w*|y[ae]\w*|[ae]c[ae]g\w*)\b"
)
_NEGATION = re.compile(
    r"\b(?:not(?! only\b)|never|no|without|won't|don't|doesn't|can't|neither|no longer|"
    r"degil\w*|olmasin|yok|istemiyorum|istemiyoruz|vazgecti[mk])\b"
    r"|\b\w{2,}(?:ma|me)(?:yacak|yecek|yacag|yeceg|sin|sun|mali|meli|yalim|yelim)\w*\b"
)
_AXES = (
    (re.compile(r"\b(?:enable\w*|turn on|switch on|etkinlestir\w*|ac(?:ik|il\w*|acag\w*|alim|in)?|aktif)\b"),
     re.compile(r"\b(?:disable\w*|turn off|switch off|devre disi|kapat\w*|kapali)\b")),
    (re.compile(r"\b(?:add|include|adding|including|ekle\w*|dahil et\w*)\b"),
     re.compile(r"\b(?:remove|exclude|omit|drop|kaldir\w*|haric tut\w*|cikar\w*)\b")),
    (re.compile(r"\b(?:use|using|choose|adopt|kullan\w*|sec(?:elim|eceg\w*|tik|tim)?)\b"),
     re.compile(r"\b(?:avoid|reject|vazgec\w*)\b")),
    (re.compile(r"\b(?:public|herkese acik)\b"), re.compile(r"\b(?:private|gizli|ozel)\b")),
    (re.compile(r"\b(?:required|mandatory|zorunlu|mecburi)\b"),
     re.compile(r"\b(?:optional|istege bagli|opsiyonel)\b")),
)
_HIGH = re.compile(
    r"\b(?:high(?:er|est)? priority|top priority|urgent|prioriti[sz]\w*|move up|"
    r"do .{1,60} first|first priority|acil|en yuksek oncelik|yuksek oncelik|"
    r"onceliklendir\w*|one al\w*|oncelik ver\w*|once yap\w*)\b"
)
_LOW = re.compile(
    r"\b(?:low(?:er|est)? priority|deprioriti[sz]\w*|backlog|not urgent|non.urgent|"
    r"not (?:a |high |top )?priority|for later|move down|dusuk oncelik|acil degil|oncelikli degil|"
    r"sonraya|daha sonra|geri plana)\b"
)
_PRIORITY_CHANGE = re.compile(
    r"\b(?:now|instead|changed|moved|new priority|art[iı]k|simdi|bundan sonra|degisti)\b"
)
_CLAUSE_BREAK = re.compile(r"[;.!?]+|\b(?:but|however|whereas|ama|ancak|fakat)\b")
_ENGLISH_CHOICE = re.compile(
    r"\b(?:use|choose|adopt|selected|settled on)\s+(?P<option>[\w -]{1,42}?)\s+"
    r"(?:for|as)\s+(?P<slot>[\w -]{1,56})[.!]*$"
)
_TURKISH_CHOICE = re.compile(
    r"(?:^|[:;,])\s*(?P<slot>[\w -]{1,56}?)\s+(?:icin|olarak)\s+"
    r"(?P<option>[\w -]{1,42}?)\s+(?:kullan|sec)\w*\b"
)
_ACTION_WORDS = frozenset("""
    avoid making without never enable disable turn switch on off active private public
    required mandatory optional reject include exclude omit drop decided agreed settled
    choose adopt selected might could would will maybe acik aktif dahil haric kapali
    kapat gizli ozel zorunlu mecburi istege bagli vazgectim vazgectik olabilir acil
    et etkinlestir olmayacak olmayacagiz degil yok istemiyorum
""".split())


@dataclass
class _Topic:
    words: tuple[set[str], ...]
    concepts: set[int]
    phrases: set[int]


def _topic(text: str) -> _Topic:
    text = fold(text)
    topic_text = text
    for pattern in (_LOW, _HIGH, _POSTPONED, _NEGATION, _GENERIC_ENDING):
        topic_text = pattern.sub(" ", topic_text)
    for positive, negative in _AXES:
        topic_text = positive.sub(" ", negative.sub(" ", topic_text))
    tokens = _tokens(topic_text)
    found = _concepts(tuple(map(_concept_forms, tokens)))
    words = []
    for token in dict.fromkeys(tokens):
        if len(token) < 4 or token in _STOP_WORDS | _ACTION_WORDS | _GENERIC or token.isdecimal():
            continue
        forms = _concept_forms(token) - _GENERIC - _ACTION_WORDS
        if forms:
            words.append(forms)
    return _Topic(tuple(words), set(found) - _GENERIC_CONCEPTS,
                  {concept for concept, length in found.items() if length > 1})


def features(text: str) -> set[str]:
    """Return normalized lexical and bilingual concept keys for candidate retrieval."""
    topic = _topic(text)
    return {form for forms in topic.words for form in forms} | {
        f"concept:{concept}" for concept in topic.concepts
    }


def _shared_words(left: _Topic, right: _Topic) -> int:
    # Multiple inflections of a single word count as one shared anchor.
    remaining = list(right.words)
    shared = 0
    for forms in left.words:
        match = next((index for index, other in enumerate(remaining) if forms & other), None)
        if match is not None:
            shared += 1
            remaining.pop(match)
    return shared


def _related(left: _Topic, right: _Topic, similarity: float) -> bool:
    words = _shared_words(left, right)
    concepts = left.concepts & right.concepts
    specific_phrase = concepts & (left.phrases | right.phrases)
    if not (words or concepts):
        return False
    breadth = max(len(left.words), len(right.words))
    return (words >= 2 and words >= 0.4 * breadth or len(concepts) >= 2
            or bool(specific_phrase) or breadth == 1 or similarity >= 0.80)


def _decision(fact: dict, text: str) -> bool:
    explicit = (fact.get("kind") == "decision" or fact.get("state") == "decided"
                or _DECIDED.search(text) or _DECISION_START.match(text)
                or _POLICY_DECISION.search(text) or re.match(r"^(?:decision|karar)\s*:", text))
    return bool(explicit and "?" not in text and not _TENTATIVE.search(text)
                and not _CONDITIONAL.search(text))


def _opposites(left: str, right: str) -> bool:
    left_negative, right_negative = bool(_NEGATION.search(left)), bool(_NEGATION.search(right))
    for positive, negative in _AXES:
        left_sides = bool(positive.search(left)), bool(negative.search(left))
        right_sides = bool(positive.search(right)), bool(negative.search(right))
        if sum(left_sides) == sum(right_sides) == 1:
            if (left_sides[0] != left_negative) != (right_sides[0] != right_negative):
                return True
    return left_negative != right_negative and not (
        any(negative.search(left) for _, negative in _AXES)
        or any(negative.search(right) for _, negative in _AXES)
    )


def _conflict(left: str, right: str, same_item: bool) -> bool:
    left_clauses = [clause for clause in _CLAUSE_BREAK.split(left) if clause.strip()]
    right_clauses = [clause for clause in _CLAUSE_BREAK.split(right) if clause.strip()]
    return any(
        _opposites(a, b)
        and (same_item and len(left_clauses) == len(right_clauses) == 1
             or _related(_topic(a), _topic(b), 0.0))
        for a in left_clauses for b in right_clauses
    )


def _different_choices(left: str, right: str) -> bool:
    if _NEGATION.search(left) or _NEGATION.search(right):
        return False
    left_choice = _ENGLISH_CHOICE.search(left) or _TURKISH_CHOICE.search(left)
    right_choice = _ENGLISH_CHOICE.search(right) or _TURKISH_CHOICE.search(right)
    if not left_choice or not right_choice:
        return False
    left_slot, right_slot = (_topic(choice["slot"]) for choice in (left_choice, right_choice))
    left_option, right_option = (_tokens(choice["option"]) for choice in (left_choice, right_choice))
    return (_related(left_slot, right_slot, 0.0) and left_option != right_option
            and not set(left_option) & set(right_option))


def _priority(fact: dict, text: str) -> int:
    low = bool(_LOW.search(text) or fact.get("state") == "postponed" or _POSTPONED.search(text))
    high = bool(_HIGH.search(_LOW.sub(" ", text)))
    return 0 if low == high else (1 if high else -1)


def _idea(fact: dict, text: str) -> bool:
    return bool(fact.get("kind") == "idea" or fact.get("state") == "suggested"
                or _TENTATIVE.search(text) or _QUESTION_IDEA.search(text))


def classify(left: dict, right: dict, similarity: float = 0.0) -> tuple[str, str] | None:
    """Compare the earlier and later facts and explain one likely relationship."""
    if left.get("key") and left.get("key") == right.get("key"):
        return None
    left_text, right_text = (fold(fact["text"]).replace("’", "'").strip() for fact in (left, right))
    left_topic, right_topic = _topic(left_text), _topic(right_text)
    related = _related(left_topic, right_topic, similarity)
    same_item = bool(left.get("item_id") and left["item_id"] == right.get("item_id"))
    left_project, right_project = left.get("project_id"), right.get("project_id")
    cross_project = left_project and right_project and left_project != right_project

    if cross_project:
        if related:
            return "connection", "The two projects mention a shared topic."
        if similarity >= 0.91 and min(len(left_topic.words), len(right_topic.words)) >= 3:
            return "connection", "The two projects use different wording for a similar topic."
        return None

    if _decision(left, left_text) and _decision(right, right_text):
        if ((related or same_item) and _conflict(left_text, right_text, same_item)
                or _different_choices(left_text, right_text)):
            return "conflict", "The later decision takes a different position on the same topic."

    if related or same_item:
        earlier, later = _priority(left, left_text), _priority(right, right_text)
        reopened = earlier < 0 and right.get("state") == "open"
        deferred = later < 0 and left.get("state") == "open"
        if (earlier * later == -1 or reopened or deferred
                or (later and not earlier and _PRIORITY_CHANGE.search(right_text))):
            return "priority", "The later entry changes when or how urgently to work on this topic."

    if related and not same_item and not _opposites(left_text, right_text):
        if _idea(left, left_text) or _idea(right, right_text):
            return "repeat", "Both entries describe a similar idea."
    return None
