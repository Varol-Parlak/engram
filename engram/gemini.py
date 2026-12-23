"""Import user-selected Gemini activity or explicitly labeled messages from JSON."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3

from .store import digest


_PROMPT = re.compile(r"^(?:Prompted|İstem gönderildi|İstemde bulunuldu)(?::[ \t]?|[ \t])")
_ROLES = {"user": "user", "assistant": "assistant", "model": "assistant"}
_SUMMARIES = ("digest", "summary")


def _records(data):
    if isinstance(data, dict) and data.get("type") not in _SUMMARIES:
        for key in ("activities", "conversations"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    for record in data if isinstance(data, list) else [data]:
        if (isinstance(record, dict) and record.get("type") not in _SUMMARIES
                and isinstance(record.get("messages"), list)):
            for message in record["messages"]:
                yield message if isinstance(message, dict) and "role" in message else None
        else:
            yield record


def _message(record):
    if not isinstance(record, dict) or record.get("type") in _SUMMARIES:
        return None
    if "role" in record:
        role = record["role"]
        speaker = _ROLES.get(role) if isinstance(role, str) else None
        body = record.get("content")
    else:
        title = record.get("title")
        prefix = _PROMPT.match(title) if isinstance(title, str) else None
        if not prefix:
            return None
        speaker, body = "user", title[prefix.end():]
    if speaker and isinstance(body, str) and body.strip():
        stamp = record.get("time", record.get("timestamp", record.get("created_at")))
        return speaker, body, stamp
    return None


def _written(stamp):
    if isinstance(stamp, str):
        try:
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc).isoformat(), False
            return stamp, True
        except (ValueError, OverflowError):
            pass
    return None, True


def import_gemini(store, path: Path) -> dict:
    """Capture recognized messages and report coverage of successful records.

    Known dates include duplicates, which also count toward uncertain dates if
    their original date is unknown. Skipped records have an unsupported shape
    or role. Failures count unreadable files and messages that cannot be saved.
    """
    result = dict(added=0, duplicates=0, skipped=0, failures=0,
                  earliest=None, latest=None, uncertain=0)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        result["failures"] = 1
        return result

    for record in _records(data):
        message = _message(record)
        if message is None:
            result["skipped"] += 1
            continue
        speaker, body, stamp = message
        written, uncertain = _written(stamp)
        try:
            key = digest(json.dumps([speaker, written, body], ensure_ascii=False))
            origin = f"gemini://{key}"
            # Each message is an independent record. Folder-level copy detection
            # would otherwise drop repeated text written on different dates.
            revision = store.capture(origin, body, root=origin, identity=key,
                                     written=written, speaker=speaker, uncertain=uncertain)
        except (sqlite3.Error, UnicodeError):
            result["failures"] += 1
            continue
        result["added" if revision else "duplicates"] += 1
        if uncertain:
            result["uncertain"] += 1
        else:
            result["earliest"] = min(result["earliest"] or written, written)
            result["latest"] = max(result["latest"] or written, written)
    return result
