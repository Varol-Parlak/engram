"""Identifiers and conservative matching for excluded evidence."""

from collections import defaultdict
from hashlib import sha256
import re
import unicodedata

from .search import fold


def _key(text):
    return sha256(text.encode("utf-8")).hexdigest()


def evidence_id(revision_id, start, end):
    return _key(f"{revision_id}:{start}:{end}")


def _tokens(text):
    for match in re.finditer(r"\w+(?:[\u0300-\u036f]+\w*)*|[^\w\s]", text):
        if match[0][0].isalnum() or unicodedata.category(match[0][0]).startswith("S"):
            yield fold(match[0]), match.start(), match.end()


def fingerprint(text):
    words = [word for word, _, _ in _tokens(text)]
    if not words:
        return 0, "", ""
    return len(words), _key(words[0]), _key("\x00".join(words))


class Exclusions:
    def __init__(self, rows):
        self.positions = defaultdict(list)
        self.copies = defaultdict(set)
        for revision_id, start, end, count, first, checksum in rows:
            self.positions[revision_id].append((start, end))
            if count:
                self.copies[first].add((count, checksum))

    def copied(self, text):
        if not self.copies:
            return
        tokens = list(_tokens(text))
        for index, (word, start, _) in enumerate(tokens):
            for count, checksum in self.copies.get(_key(word), ()):
                end = index + count
                if end <= len(tokens) and _key("\x00".join(t[0] for t in tokens[index:end])) == checksum:
                    yield start, tokens[end - 1][2], checksum

    def intervals(self, revision_id, text, permissions=()):
        ranges = list(self.positions.get(revision_id, ()))
        ranges.extend((start, end) for start, end, _ in self.copied(text)
                      if not any(left <= start and end <= right for left, right in permissions))
        return sorted(ranges)

    def segments(self, revision_id, text, permissions=()):
        position = 0
        for start, end in self.intervals(revision_id, text, permissions):
            if position < start:
                yield position, text[position:start]
            position = max(position, end)
        if position < len(text):
            yield position, text[position:]
