"""Read one export entry at a time without loading the enclosing JSON array."""

import codecs
import json
import re


_CHUNK = 64 * 1024
_MAX_VALUE = 128 * 1024 * 1024
_SPACE = re.compile(r"[ \t\r\n]*")
_WRAPPERS = ("conversations", "activities")


class ExportReader:
    """A bounded UTF-8 cursor. The standard JSON decoder handles each complete value."""

    def __init__(self, stream, limit):
        self.stream = stream
        self.remaining = limit
        self.utf8 = codecs.getincrementaldecoder("utf-8-sig")()
        self.decoder = json.JSONDecoder()
        self.buffer = ""
        self.pos = 0
        self.eof = False
        self.root = {}
        self.wrappers = set()

    def _fill(self, minimum=1):
        self.buffer = self.buffer[self.pos:]
        self.pos = 0
        pieces = [self.buffer]
        while minimum > 0 and not self.eof:
            raw = self.stream.read(min(_CHUNK, self.remaining + 1))
            self.remaining -= len(raw)
            if self.remaining < 0:
                raise ValueError("Conversation JSON exceeds the import limit")
            self.eof = not raw
            decoded = self.utf8.decode(raw, final=self.eof)
            pieces.append(decoded)
            minimum -= len(decoded)
        self.buffer = "".join(pieces)

    def _peek(self):
        while True:
            self.pos = _SPACE.match(self.buffer, self.pos).end()
            if self.pos < len(self.buffer):
                return self.buffer[self.pos]
            if self.eof:
                return ""
            self._fill()

    def _expect(self, token):
        if self._peek() != token:
            raise ValueError(f"Expected {token!r} in conversation export")
        self.pos += 1

    def _value(self):
        token = self._peek()
        if not token or token in ",:]}":
            raise ValueError("Missing JSON value")
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buffer, self.pos)
            except json.JSONDecodeError:
                if self.eof:
                    raise
            else:
                if end - self.pos > _MAX_VALUE:
                    raise ValueError("One conversation exceeds the import limit")
                # A chunk may end halfway through a number, including its exponent.
                if (type(value) not in (int, float) or self.eof
                        or (end < len(self.buffer) and self.buffer[end] in " \r\n\t,]}:")):
                    self.pos = end
                    return value
            # Grow geometrically for long conversations. Limit a single unfinished
            # value so a malformed first entry can't buffer a multi-GB document.
            pending = len(self.buffer) - self.pos
            if pending > _MAX_VALUE:
                raise ValueError("One export entry is too large or malformed")
            self._fill(min(pending, _MAX_VALUE + 1 - pending))

    def _array(self, section):
        self._expect("[")
        if self._peek() != "]":
            while True:
                yield section, self._value()
                if self._peek() == "]":
                    break
                self._expect(",")
        self._expect("]")

    def _object(self):
        self._expect("{")
        if self._peek() != "}":
            while True:
                key = self._value()
                if not isinstance(key, str) or key in self.wrappers or key in self.root:
                    raise ValueError("Invalid or duplicate export field")
                self._expect(":")
                if key in _WRAPPERS and self._peek() == "[":
                    self.wrappers.add(key)
                    yield from self._array(key)
                else:
                    self.root[key] = self._value()
                if self._peek() == "}":
                    break
                self._expect(",")
        self._expect("}")
        yield None, self.root

    def records(self):
        token = self._peek()
        if token == "[":
            yield from self._array(None)
        elif token == "{":
            yield from self._object()
        else:
            yield None, self._value()
        if self._peek():
            raise ValueError("Unexpected data after conversation export")
