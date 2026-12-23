"""Bounded lexical and cached-vector candidates for comparing dated facts."""

from array import array
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterator
from contextlib import closing
from heapq import nlargest
import math
from pathlib import Path
from random import Random
import sqlite3
import struct

from .patterns import features
from .vectors import CHUNK_SIZE


_MAX_POSTING_SIZE = 128
_MAX_TERMS_PER_FACT = 12
_MAX_LEXICAL_NEIGHBORS = 12
_MAX_VECTOR_NEIGHBORS = 8
_EXACT_VECTOR_LIMIT = 64
_PROJECTION_COUNT = 8
_PROJECTION_RADIUS = 12


def _cached_vectors(facts: list[dict], path: Path) -> dict[int, array]:
    vectors = {}
    chunks = {}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            for index, fact in enumerate(facts):
                key, offset = fact["vector_key"], fact["offset"]
                row = db.execute(
                    """SELECT offset, vector FROM chunks
                       WHERE key=? AND offset<=? AND offset>? AND vector IS NOT NULL
                       ORDER BY offset DESC LIMIT 1""",
                    (key, offset, offset - CHUNK_SIZE),
                ).fetchone()
                if row is None:
                    continue
                chunk_offset, blob = row
                chunk = (key, chunk_offset)
                if chunk not in chunks:
                    chunks[chunk] = None
                    if isinstance(blob, bytes) and blob and len(blob) % 4 == 0:
                        values = struct.unpack(f"<{len(blob) // 4}f", blob)
                        norm = math.hypot(*values)
                        if norm and math.isfinite(norm):
                            chunks[chunk] = array("f", (value / norm for value in values))
                if chunks[chunk] is not None:
                    vectors[index] = chunks[chunk]
    except (OSError, sqlite3.Error):
        # The sidecar is optional. Lexical candidates still work on their own.
        return {}
    return vectors


def _lexical_neighbors(index, terms, postings):
    eligible = (
        (len(postings[term]), term)
        for term in terms
        if 1 < len(postings[term]) <= _MAX_POSTING_SIZE
    )
    scores = defaultdict(float)
    for size, term in sorted(eligible)[:_MAX_TERMS_PER_FACT]:
        posting = postings[term]
        for left in posting[:bisect_left(posting, index)]:
            scores[left] += 1 / size
    return nlargest(_MAX_LEXICAL_NEIGHBORS, scores, key=lambda left: (scores[left], left))


def _projection_indexes(vectors):
    by_dimension = defaultdict(list)
    for index, vector in vectors.items():
        by_dimension[len(vector)].append(index)

    tables = {}
    for dimension, indexes in by_dimension.items():
        if len(indexes) <= _EXACT_VECTOR_LIMIT:
            tables[dimension] = [(indexes, {index: rank for rank, index in enumerate(indexes)})]
            continue
        random = Random(dimension)
        projections = []
        for _ in range(_PROJECTION_COUNT):
            axis = [random.gauss(0, 1) for _ in range(dimension)]
            ordered = sorted(indexes, key=lambda index: math.sumprod(axis, vectors[index]))
            projections.append((ordered, {index: rank for rank, index in enumerate(ordered)}))
        tables[dimension] = projections
    return tables


def _vector_neighbors(index, tables):
    if len(tables) == 1:
        indexes, ranks = tables[0]
        return set(indexes[:ranks[index]])

    candidates = set()
    for indexes, ranks in tables:
        rank = ranks[index]
        start = max(0, rank - _PROJECTION_RADIUS)
        end = rank + _PROJECTION_RADIUS + 1
        candidates.update(left for left in indexes[start:end] if left < index)
    return candidates


def candidate_pairs(facts: list[dict], vector_path: Path) -> Iterator[tuple[int, int, float]]:
    """Yield unique earlier/later fact indices and their cached cosine, or zero if unavailable.

    Each later fact can contribute up to 12 lexical and 8 semantic neighbors.
    Large vector groups use projection neighbors to bound exact cosine comparisons.
    """
    if len(facts) < 2:
        return

    all_terms = [features(fact["text"]) for fact in facts]
    postings = defaultdict(list)
    for index, terms in enumerate(all_terms):
        for term in terms:
            if len(postings[term]) <= _MAX_POSTING_SIZE:
                postings[term].append(index)

    vectors = _cached_vectors(facts, vector_path)
    tables = _projection_indexes(vectors)
    for right, terms in enumerate(all_terms):
        lexical = _lexical_neighbors(right, terms, postings)
        right_vector = vectors.get(right)
        semantic = {}
        if right_vector is not None:
            for left in _vector_neighbors(right, tables[len(right_vector)]):
                semantic[left] = max(-1.0, min(1.0, math.sumprod(vectors[left], right_vector)))
        neighbors = set(lexical)
        neighbors.update(
            nlargest(_MAX_VECTOR_NEIGHBORS, semantic, key=lambda left: (semantic[left], left))
        )
        for left in sorted(neighbors):
            score = semantic.get(left)
            if score is None:
                left_vector = vectors.get(left)
                if (left_vector is not None and right_vector is not None
                        and len(left_vector) == len(right_vector)):
                    score = max(-1.0, min(1.0, math.sumprod(left_vector, right_vector)))
                else:
                    score = 0.0
            yield left, right, score
