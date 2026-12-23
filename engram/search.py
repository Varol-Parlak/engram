"""Offline lexical retrieval and a small bilingual concept-matching experiment."""

import re
import unicodedata


_TURKISH_CASE = str.maketrans({"I": "ı", "İ": "i"})
_WORD = re.compile(r"([^\W_]+)(?:['’][^\W_]+)?")
_STOP_WORDS = frozenset(
    "a an and are as at be by for from in is it my of on or that the to with "
    "bir bu da de en icin ile mi mu su ve veya".split()
)
_CASE_SUFFIXES = (
    "a", "e", "i", "u", "ya", "ye", "yi", "yu", "ni", "nu", "na", "ne",
    "da", "de", "ta", "te", "dan", "den", "tan", "ten", "nda", "nde",
    "ndan", "nden", "in", "un", "nin", "nun",
)
_POSSESSIVE_SUFFIXES = (
    "im", "um", "imiz", "umuz", "iniz", "unuz", "m", "miz", "muz", "si", "su",
)

# Aliases describe a concept in either language. Multiword aliases keep common
# terms such as "voice" and "assistant" from creating matches on their own.
_CONCEPTS = (
    ("voice command", "voice control", "spoken command", "sesli komut", "sesle kontrol"),
    ("coding assistant", "code assistant", "programming assistant", "kod asistani", "kod yardimcisi"),
    ("subtitle", "caption", "altyazi", "alt yazi"),
    ("game", "video game", "oyun"),
    ("real time", "live caption", "gercek zamanli", "anlik"),
    ("backup", "back up", "yedek", "yedekleme"),
    ("restore", "recovery", "geri yukleme", "kurtarma"),
    ("bug", "error", "defect", "hata", "ariza"),
    ("deadline", "due date", "son tarih", "teslim tarihi"),
    ("notification", "alert", "bildirim", "uyari"),
    ("reminder", "hatirlatma"),
    ("meeting", "toplanti", "gorusme"),
    ("travel", "trip", "seyahat", "gezi"),
    ("grocery", "groceries", "shopping list", "market alisverisi", "alisveris listesi"),
    ("offline", "no internet", "cevrimdisi", "cevrim disi", "internetsiz"),
    ("search", "lookup", "arama", "ara"),
    ("sync", "synchronization", "esitleme", "senkronizasyon"),
)
_ALIASES = tuple(tuple(tuple(alias.split()) for alias in group) for group in _CONCEPTS)


def fold(text: str) -> str:
    """Normalize case and accents for accent-insensitive search."""
    text = unicodedata.normalize("NFC", text).translate(_TURKISH_CASE).casefold()
    text = unicodedata.normalize("NFKD", text).replace("ı", "i")
    return "".join(char for char in text if not unicodedata.combining(char))


def _tokens(text: str) -> tuple[str, ...]:
    # Turkish proper names retain their searchable form before an apostrophe.
    return tuple(_WORD.findall(fold(text)))


def _strip_suffixes(word: str, suffixes: tuple[str, ...]) -> set[str]:
    return {
        word[:-len(suffix)]
        for suffix in suffixes
        if len(word) >= len(suffix) + 4 and word.endswith(suffix)
    }


def _forms(word: str) -> set[str]:
    # Try outer case endings before possessive and plural endings. Keeping the
    # original form and a four-character minimum limits overmatching.
    forms = {word} | _strip_suffixes(word, _CASE_SUFFIXES)
    forms |= {stem for form in forms for stem in _strip_suffixes(form, _POSSESSIVE_SUFFIXES)}
    forms |= {stem for form in forms for stem in _strip_suffixes(form, ("lar", "ler"))}
    return forms


def _concept_forms(word: str) -> set[str]:
    return _forms(word) | _strip_suffixes(word, ("s",))


def _concepts(forms: tuple[set[str], ...]) -> set[int]:
    return {
        concept
        for concept, aliases in enumerate(_ALIASES)
        if any(
            all(
                term in token_forms
                for term, token_forms in zip(alias, forms[start:start + len(alias)], strict=True)
            )
            for alias in aliases
            for start in range(len(forms) - len(alias) + 1)
        )
    }


def _query_features(query: str, semantic: bool) -> tuple[dict[str, set[str]], dict[int, float]]:
    tokens = _tokens(query)
    words = {word: _forms(word) for word in tokens if word not in _STOP_WORDS}
    if not semantic:
        return words, {}

    forms = tuple(map(_concept_forms, tokens))
    concepts = dict.fromkeys(_concepts(forms), 0.8)
    if "for" in tokens:
        # In "feature for project", the feature is the main search intent.
        first_context_word = tokens.index("for")
        concepts.update(dict.fromkeys(_concepts(forms[:first_context_word]), 3.0))
    return words, concepts


def _score(query_words: dict[str, set[str]], query_concepts: dict[int, float], text: str) -> float:
    tokens = _tokens(text)
    words = set(tokens) - _STOP_WORDS
    word_forms = set().union(*map(_forms, words))
    lexical_score = sum(
        1.0 if word in words else 0.6 if forms & word_forms else 0.0
        for word, forms in query_words.items()
    )
    if not query_concepts:
        return lexical_score
    concepts = _concepts(tuple(map(_concept_forms, tokens)))
    return lexical_score + sum(query_concepts.get(concept, 0.0) for concept in concepts)


def score(query: str, text: str, *, semantic: bool = True) -> float:
    """Return the strength of lexical and optional bilingual concept matches."""
    query_words, query_concepts = _query_features(query, semantic)
    return _score(query_words, query_concepts, text)


def rank(query: str, passages: list[str], *, semantic: bool = True) -> list[int]:
    """Return matching passage indexes in descending score and input tie order."""
    query_words, query_concepts = _query_features(query, semantic)
    if not query_words and not query_concepts:
        return []

    matches = []
    for index, passage in enumerate(passages):
        relevance = _score(query_words, query_concepts, passage)
        if relevance > 0:
            matches.append((index, relevance))
    matches.sort(key=lambda match: match[1], reverse=True)
    return [index for index, _ in matches]
