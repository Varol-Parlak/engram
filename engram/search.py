"""Offline lexical retrieval and a small bilingual concept-matching experiment."""

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from math import fsum, log
import re
import unicodedata


_TURKISH_CASE = str.maketrans({"I": "ı", "İ": "i"})
_WORD = re.compile(r"([^\W_]+)(?:['’][^\W_]+)?")
_STOP_WORDS = frozenset(
    "a an and are as at be by for from in is it my of on or that the to with "
    "benim bir bu da de en icin ile mi mu su ve veya".split()
)
_CASE_SUFFIXES = (
    "a", "e", "i", "u", "ya", "ye", "yi", "yu", "ni", "nu", "na", "ne",
    "da", "de", "ta", "te", "dan", "den", "tan", "ten", "nda", "nde",
    "ndan", "nden", "in", "un", "nin", "nun",
)
_POSSESSIVE_SUFFIXES = (
    "im", "um", "imiz", "umuz", "iniz", "unuz", "m", "miz", "muz", "si", "su",
)
_VERB_SUFFIXES = (
    "iyor", "uyor", "di", "du", "ti", "tu", "mis", "mus", "mak", "mek",
    "dik", "duk", "dig", "dug", "acak", "ecek", "acag", "eceg",
)
_INNER_SUFFIXES = ("lar", "ler", *_VERB_SUFFIXES)

# Aliases describe a concept in either language. Multiword aliases keep common
# terms such as "voice" and "assistant" from creating matches on their own.
_CONCEPTS = (
    ("choose", "chose", "chosen", "choice", "decide", "decided", "decision", "karar", "sectim", "sectik"),
    ("suggest", "suggested", "suggestion", "proposal", "proposed", "oneri", "onerdi"),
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
    ("map", "harita", "kroki"),
    ("spring", "water source", "water fountain", "cesme", "su kaynagi", "su noktasi"),
    ("dry", "dried up", "kuru", "kurumus"),
    ("trail", "hiking", "yuruyus", "patika"),
    ("mountain pass", "gecit"),
    ("detour", "alternate route", "alternative route", "alternatif rota", "alternatif yol"),
    ("closed", "blocked", "kapali"),
    ("borrow", "borrowing", "loan", "odunc"),
    ("book", "kitap"),
    ("return date", "iade tarihi", "geri verme tarihi"),
    ("freezer", "dondurucu"),
    ("drawer", "cekmece"),
    ("empty", "bos", "bosalt"),
    ("date", "tarih"),
    ("group", "categorize", "grupla", "gruplamak", "ayir", "ayirmak"),
    ("repository", "repo", "kod deposu", "depo"),
    ("command box", "command field", "komut kutusu", "komut alani"),
    ("text", "metin", "yazi"),
    ("switch", "change", "degistir", "degistirme"),
    ("erase", "delete", "sil", "silinir", "siliniyor"),
    ("bookmark", "yer imi", "sayfa isareti"),
    ("photo", "photograph", "picture", "fotograf", "resim"),
    ("page", "sayfa"),
    ("spice", "baharat"),
    ("bottle", "sise"),
    ("jar", "kavanoz"),
    ("lid", "cap", "kapak", "kapag"),
    ("label", "etiket"),
    ("print", "printed", "baski", "basili"),
    ("barcode", "bar code", "barkod"),
    ("color", "colour", "colored", "coloured", "renk", "reng", "renkli"),
    ("market stall", "stall", "tezgah"),
    ("outdoor market", "street market", "pazar", "semt pazari"),
    ("previous", "last", "onceki", "son"),
    ("wake", "waking", "resume", "uyanma", "uyandirma"),
    ("reopen", "open again", "yeniden ac", "yeniden acma"),
    ("line", "satir"),
    ("output", "cikti"),
    ("preview", "onizleme", "on izleme"),
    ("sample", "example", "ornek", "deneme"),
    ("monthly", "per month", "aylik"),
    ("total", "sum", "toplam"),
    ("exclude", "remove", "haric tut", "cikar", "sayma"),
    ("compass", "pusula"),
    ("bearing", "direction", "heading", "yon", "istikamet"),
    ("editor", "editoru", "duzenleyici"),
    ("focus", "odak", "odag"),
    ("summary", "ozet"),
    ("aloud", "out loud", "read out", "sesli"),
    ("filename", "file name", "dosya adi"),
    ("apostrophe", "single quote", "kesme isareti", "tirnak"),
    ("export", "disa aktar", "disa aktarma"),
    ("screenshot", "screen capture", "ekran goruntusu"),
    ("name", "isim", "ismi", "ismim"),
)
_ALIASES_BY_FIRST_WORD = defaultdict(list)
for _concept_id, _group in enumerate(_CONCEPTS):
    for _alias in _group:
        _first, *_rest = _alias.split()
        _ALIASES_BY_FIRST_WORD[_first].append((_concept_id, _rest))


def fold(text: str) -> str:
    """Normalize case and accents for accent-insensitive search."""
    if text.isascii():
        return text.lower()
    text = unicodedata.normalize("NFC", text).translate(_TURKISH_CASE).casefold()
    text = unicodedata.normalize("NFKD", text).replace("ı", "i")
    return "".join(char for char in text if not unicodedata.combining(char))


def _tokens(text: str) -> tuple[str, ...]:
    # Turkish proper names retain their searchable form before an apostrophe.
    return tuple(_WORD.findall(fold(text)))


def _strip_suffixes(word: str, suffixes: tuple[str, ...], minimum: int = 4) -> set[str]:
    if len(word) <= minimum or not word.endswith(suffixes):
        return set()
    return {
        word[:-len(suffix)]
        for suffix in suffixes
        if len(word) >= len(suffix) + minimum and word.endswith(suffix)
    }


@lru_cache(maxsize=8192)
def _forms(word: str, minimum: int = 3) -> frozenset[str]:
    # Strip outer Turkish endings first. Allow the short noun "ev" only,
    # rather than creating two-letter roots for unrelated words.
    if word.startswith("ev") and minimum == 3:
        minimum = 2
    forms = {word} | _strip_suffixes(word, ("daki", "deki", "taki", "teki", "ndaki", "ndeki"), minimum)
    forms |= {stem for form in forms for stem in _strip_suffixes(form, _CASE_SUFFIXES, minimum)}
    forms |= {stem for form in forms for stem in _strip_suffixes(form, _POSSESSIVE_SUFFIXES, minimum)}
    forms |= {stem for form in forms for stem in _strip_suffixes(form, _INNER_SUFFIXES, minimum)}

    # Inflected nouns can themselves be gerunds (embeddings -> embedding -> embed).
    nouns = {word} | _strip_suffixes(word, ("s", "es"), minimum)
    forms |= nouns
    forms |= {stem + "y" for stem in _strip_suffixes(word, ("ies",), minimum - 1)}
    for noun in nouns:
        for stem in _strip_suffixes(noun, ("ing", "ed"), max(4, minimum)):
            forms.update((stem, stem + "e"))
            if stem[-1] == stem[-2] and stem[-1] not in "aeiou":
                forms.add(stem[:-1])
    return frozenset(forms)


@lru_cache(maxsize=8192)
def _concept_forms(word: str, forms: frozenset[str] | None = None) -> frozenset[str]:
    if forms is None:
        forms = _forms(word)
    return frozenset(forms | _strip_suffixes(word, ("inca", "ince", "unca", "unce", "iyorlar", "uyorlar")))


def _concepts(forms: tuple[set[str], ...]) -> dict[int, int]:
    """Return each concept and the length of its longest matching alias."""
    concepts = {}
    for start, token_forms in enumerate(forms):
        for token in token_forms:
            for concept, suffix in _ALIASES_BY_FIRST_WORD.get(token, ()):
                tail = start + 1
                if tail + len(suffix) <= len(forms) and all(
                    term in form for term, form in zip(suffix, forms[tail:tail + len(suffix)], strict=True)
                ):
                    concepts[concept] = max(concepts.get(concept, 0), len(suffix) + 1)
    return concepts


def _query_features(query: str, semantic: bool) -> tuple[dict[str, set[str]], dict[int, float]]:
    tokens = _tokens(query)
    words = {word: _forms(word) for word in tokens if word not in _STOP_WORDS}
    if not semantic:
        return words, {}

    forms = tuple(_concept_forms(word, words.get(word)) for word in tokens)
    concepts = {concept: 0.8 + 0.2 * (length - 1) for concept, length in _concepts(forms).items()}
    if "for" in tokens:
        # In "feature for project", the feature is the main search intent.
        first_context_word = tokens.index("for")
        for concept in _concepts(forms[:first_context_word]):
            concepts[concept] += 2.2
    return words, concepts


@dataclass
class _Passage:
    words: set[str]
    forms: set[str]
    concepts: set[int]


def _passage_features(text: str, semantic: bool) -> _Passage:
    tokens = _tokens(text)
    words = set(tokens) - _STOP_WORDS
    by_word = {word: _forms(word) for word in set(tokens)}
    forms = {form for word in words for form in by_word[word]}
    concepts = set()
    if semantic:
        aliases = {word: _concept_forms(word, forms) for word, forms in by_word.items()}
        concepts = set(_concepts(tuple(aliases[word] for word in tokens)))
    return _Passage(words, forms, concepts)


def idf_weights(query_words, df_lookup, total_docs: int) -> dict[str, float]:
    """Scale the most common query term to one, bounding the influence of rare names."""
    df = df_lookup if callable(df_lookup) else lambda word: df_lookup.get(word, 0)
    weights = {word: 1.0 + log((total_docs + 1) / (df(word) + 1)) for word in query_words}
    base = min(weights.values(), default=1.0)
    return {word: min(4.0, weight / base) for word, weight in weights.items()}


def _score(query_words: dict[str, set[str]], query_concepts: dict[int, float], passage: _Passage,
           idf: dict[str, float] | None = None) -> float:
    weights = idf or {}
    lexical_score = fsum(
        weights.get(word, 1.0) * (1.0 if word in passage.words else 0.6 if forms & passage.forms else 0.0)
        for word, forms in query_words.items()
    )
    return lexical_score + fsum(query_concepts[concept] for concept in query_concepts.keys() & passage.concepts)


def score(query: str, text: str, *, semantic: bool = True, idf: dict[str, float] | None = None) -> float:
    """Return the strength of lexical and optional bilingual concept matches."""
    query_words, query_concepts = _query_features(query, semantic)
    if not query_words and not query_concepts:
        return 0.0
    return _score(query_words, query_concepts, _passage_features(text, bool(query_concepts)), idf)


def rank(query: str, passages: list[str], *, semantic: bool = True) -> list[int]:
    """Return matching passage indexes in descending score and input tie order."""
    query_words, query_concepts = _query_features(query, semantic)
    if not query_words and not query_concepts:
        return []

    matches = []
    for index, text in enumerate(passages):
        passage = _passage_features(text, bool(query_concepts))
        relevance = _score(query_words, query_concepts, passage)
        if relevance > 0:
            matches.append((index, relevance))
    matches.sort(key=lambda match: match[1], reverse=True)
    return [index for index, _ in matches]


class SearchIndex:
    """Index passage features once and score only candidates for each query."""

    def __init__(self, *, semantic: bool = True) -> None:
        self._semantic = semantic
        self._entries: dict[str, tuple[int, _Passage]] = {}
        self._postings: dict[str | int, set[str]] = defaultdict(set)

    def add(self, key: str, text: str) -> None:
        """Add a passage or replace its features while preserving its order."""
        passage = _passage_features(text, self._semantic)
        features = passage.forms | passage.concepts
        order = len(self._entries)
        old_features = set()
        if key in self._entries:
            order, previous = self._entries[key]
            old_features = previous.forms | previous.concepts

        for feature in old_features - features:
            posting = self._postings[feature]
            posting.remove(key)
            if not posting:
                del self._postings[feature]
        for feature in features - old_features:
            self._postings[feature].add(key)
        self._entries[key] = order, passage

    def rank(self, query: str) -> list[str]:
        """Return passage keys in descending score and insertion tie order."""
        query_words, query_concepts = _query_features(query, self._semantic)
        features = {form for forms in query_words.values() for form in forms} | query_concepts.keys()
        candidates = {key for feature in features for key in self._postings.get(feature, ())}

        matches = []
        for key in candidates:
            order, passage = self._entries[key]
            matches.append((-_score(query_words, query_concepts, passage), order, key))
        matches.sort()
        return [key for _, _, key in matches]
