"""Import messages from user-selected AI conversation exports."""

from collections import defaultdict
from datetime import datetime, timezone
import heapq
import json
from pathlib import Path
import re
import sqlite3
import struct
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from .gemini import _message as _activity_message, _written
from .store import digest


_MAX_JSON = 64 * 1024 * 1024
_MAX_EXPANDED = 128 * 1024 * 1024
_MAX_ZIP = 256 * 1024 * 1024
_MAX_DIRECTORY = 2 * 1024 * 1024
_MAX_MEMBERS = 2048
_MEMBER = re.compile(r"(?:conversations?(?:[-_]\d+)?|(?:gemini[ -])?activity|my activity)\.json$", re.I)
_READ_ERRORS = (OSError, ValueError, RecursionError, BadZipFile, RuntimeError,
                NotImplementedError, EOFError, ZlibError)
_ROLES = {"user": "user", "human": "user", "assistant": "assistant", "model": "assistant"}
_SUMMARY_TYPES = {"summary", "digest", "conversation_summary"}


def _object(value):
    return value if isinstance(value, dict) else {}


def _field_id(record, *keys):
    for key in keys:
        value = record.get(key)
        if isinstance(value, str) and value:
            return value
        if type(value) is int:
            return str(value)
    return ""


def _excluded(record):
    return any(isinstance(record.get(key), str) and record[key].casefold() in _SUMMARY_TYPES
               for key in ("type", "content_type"))


def _timestamp(record):
    for key in ("create_time", "created_at", "timestamp", "time"):
        stamp = record.get(key)
        if type(stamp) in (int, float):
            try:
                return datetime.fromtimestamp(stamp, timezone.utc).isoformat(), False
            except (OverflowError, OSError, ValueError):
                continue
        written, uncertain = _written(stamp)
        if written is not None:
            return written, uncertain
    return None, True


def _ordered_mapping(mapping):
    """Order all branches parent-first, using timestamps among available turns."""
    children = defaultdict(list)
    ready = []
    order = {}
    for index, (key, value) in enumerate(mapping.items()):
        node = _object(value)
        stamp, _ = _timestamp(_object(node.get("message")))
        order[key] = (stamp is None, stamp or "", index, key)
        parent = node.get("parent")
        if isinstance(parent, str) and parent in mapping:
            children[parent].append(key)
        else:
            heapq.heappush(ready, order[key])
    visited = set()
    while ready:
        _, _, _, key = heapq.heappop(ready)
        visited.add(key)
        yield key, _object(mapping[key]).get("message")
        for child in children[key]:
            heapq.heappush(ready, order[child])
    # A malformed parent cycle should not hide otherwise usable messages.
    for key in sorted(mapping.keys() - visited, key=order.__getitem__):
        yield key, _object(mapping[key]).get("message")


def _groups(data):
    """Yield provider, optional conversation object, and (node ID, record) pairs."""
    if isinstance(data, dict) and not _excluded(data):
        for key in ("conversations", "activities"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        data = [data]
    flat = []
    activities = []
    for record in data:
        item = _object(record)
        if not _excluded(item):
            if isinstance(item.get("mapping"), dict):
                yield "chatgpt", item, _ordered_mapping(item["mapping"])
                continue
            for key, provider in (("chat_messages", "claude"), ("messages", "role messages")):
                if isinstance(item.get(key), list):
                    yield provider, item, (("", message) for message in item[key])
                    break
            else:
                if "role" not in item and _activity_message(item):
                    activities.append(record)
                else:
                    flat.append(record)
        else:
            flat.append(record)
    if flat:
        if any("role" in _object(record) and not _excluded(_object(record)) for record in flat):
            yield "role messages", {}, (("", record) for record in flat)
        else:
            activities.extend(flat)
    if activities:
        yield "gemini", None, (("", record) for record in activities)


def _text(value):
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        return ""
    parts = []
    for part in value:
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, dict) and part.get("type") in ("text", "input_text", "output_text"):
            if isinstance(part.get("text"), str):
                parts.append(part["text"])
    return "\n".join(parts)


def _turn(provider, record, node_id):
    if not isinstance(record, dict) or _excluded(record):
        return None
    if provider == "gemini":
        activity = _activity_message(record)
        if not activity:
            return None
        speaker, body, _ = activity
    else:
        content = record.get("content")
        if provider == "chatgpt":
            role = _object(record.get("author")).get("role")
            metadata = _object(record.get("metadata"))
            if (metadata.get("is_visually_hidden_from_conversation") or _excluded(metadata)
                    or record.get("recipient") not in (None, "all")):
                return None
            content = _object(content)
            if content.get("content_type") not in (None, "text", "multimodal_text"):
                return None
            body = _text(content.get("parts"))
        else:
            role = record.get("sender") if provider == "claude" else record.get("role")
            body = _text(content)
            if provider == "claude" and (content is None or content == []):
                body = _text(record.get("text"))
        speaker = _ROLES.get(role.casefold()) if isinstance(role, str) else None
        if not speaker or not body.strip():
            return None
    written, uncertain = _timestamp(record)
    turn_id = _field_id(record, "id", "uuid", "message_id") or node_id
    return speaker, body, written, uncertain, turn_id


def _key(*values):
    return digest(json.dumps(values, ensure_ascii=True, separators=(",", ":")))


def _was_legacy(store, record, path, speaker, body):
    # The original importer derived its key from these fields in this order.
    stamp = record.get("time", record.get("timestamp", record.get("created_at")))
    written, _ = _written(stamp)
    key = digest(json.dumps([speaker, written, body], ensure_ascii=False))
    legacy = f"gemini://{key}"
    if not store.db.execute(
            "SELECT 1 FROM sources WHERE path=? UNION SELECT 1 FROM ignored WHERE token=?",
            (legacy, digest(legacy))).fetchone():
        return False
    binding = f"conversation-legacy:{key}"
    previous_path = store.get(binding)
    if previous_path is None:
        store.set(binding, path)
        return True
    return previous_path == path


def _capture(store, provider, conversation, records, result):
    title = thread_id = ""
    if conversation is not None:
        thread_id = _field_id(conversation, "conversation_id", "uuid", "id", "thread_id")
        title = conversation.get("title") or conversation.get("name") or ""
        if not isinstance(title, str):
            title = ""
    thread_key = thread_id
    occurrences = defaultdict(int)
    found = False
    nodes = _object(conversation.get("mapping")) if conversation else {}
    for position, (node_id, record) in enumerate(records, 1):
        if provider == "chatgpt" and record is None:
            continue
        turn = _turn(provider, record, node_id)
        if turn is None:
            result["skipped"] += 1
            continue
        speaker, body, written, uncertain, turn_id = turn
        found = True
        try:
            # Anonymous threads use the title and first available turn as an anchor.
            if conversation is not None and not thread_key:
                thread_key = _key(title, turn_id or written or body, speaker)
            if not conversation:
                # Standalone records lack a thread position across separately sorted copies.
                signature = turn_id or _key(speaker, written, body)
                occurrences[signature] += 1
                identity = _key(provider, signature, 0 if turn_id else occurrences[signature])
            else:
                identity = _key(provider, thread_key, turn_id or position)
            if conversation is None:
                path = origin = f"gemini://activity/{identity}"
            else:
                scheme = "messages" if provider == "role messages" else provider
                path = f"{scheme}://message/{identity}"
                thread = quote(thread_id or thread_key, safe="", errors="replace")
                label = f"/{quote(title, safe='', errors='replace')}" if title else ""
                origin = f"{scheme}://conversation/{thread}{label}#turn-{position}"
            link = None
            if conversation and (node_id or turn_id):
                parent_id = (_field_id(_object(nodes.get(node_id)), "parent") if node_id else
                             _field_id(record, "parent_uuid", "parent_id", "parent_message_id"))
                link = (_key(provider, thread_key), node_id or turn_id, parent_id)
            if (provider in ("gemini", "role messages")
                    and _was_legacy(store, record, path, speaker, body)):
                revision = None
            else:
                revision = store.capture(path, body, root=path, origin=origin, identity=identity,
                                         written=written, speaker=speaker, uncertain=uncertain,
                                         deduplicate_history=True, thread=link)
        except (sqlite3.Error, UnicodeError):
            result["failures"] += 1
            continue
        result["added" if revision else "duplicates"] += 1
        if uncertain:
            result["uncertain"] += 1
        else:
            result["earliest"] = min(result["earliest"] or written, written)
            result["latest"] = max(result["latest"] or written, written)
    if conversation is not None and (conversation or found):
        result["conversations"] += 1
        head = _field_id(conversation, "current_node", "current_message_id", "leaf_message_uuid")
        if thread_key and head:
            store.set_conversation_head(_key(provider, thread_key), head)
    return found or conversation is not None


def _read_json(stream):
    data = stream.read(_MAX_JSON + 1)
    if len(data) > _MAX_JSON:
        raise ValueError("Conversation JSON exceeds the import limit")
    return json.loads(data.decode("utf-8-sig"))


def _check_zip(stream):
    # Bound the central directory before ZipFile allocates its entries.
    size = stream.seek(0, 2)
    if size > _MAX_ZIP:
        raise ValueError("Archive exceeds the import limit")
    stream.seek(max(0, size - 65557))
    tail = stream.read(65557)
    offset = tail.rfind(b"PK\x05\x06")
    if offset < 0 or len(tail) - offset < 22:
        raise BadZipFile("Missing archive directory")
    _, disk, start_disk, local_count, count, directory_size, _, comment = struct.unpack_from(
        "<4s4H2LH", tail, offset)
    if (disk or start_disk or local_count != count or count > _MAX_MEMBERS
            or directory_size > _MAX_DIRECTORY or len(tail) - offset != 22 + comment
            or (offset >= 20 and tail[offset - 20:offset - 16] == b"PK\x06\x07")):
        raise BadZipFile("Unsupported archive directory")


def _documents(path, result):
    try:
        with path.open("rb") as stream:
            if path.suffix.casefold() != ".zip":
                yield _read_json(stream)
                return
            _check_zip(stream)
            with ZipFile(stream) as archive:
                members = archive.infolist()
                if len(members) > _MAX_MEMBERS:
                    raise ValueError("Archive has too many members")
                candidates = [member for member in members if not member.is_dir()
                              and _MEMBER.fullmatch(re.split(r"[/\\]", member.filename)[-1])]
                if not candidates or sum(member.file_size for member in candidates) > _MAX_EXPANDED:
                    raise ValueError("Archive contains no supported export or exceeds the import limit")
                for member in candidates:
                    try:
                        if member.file_size > _MAX_JSON:
                            raise ValueError("Conversation JSON exceeds the import limit")
                        with archive.open(member) as document:
                            yield _read_json(document)
                    except _READ_ERRORS:
                        result["failures"] += 1
    except _READ_ERRORS:
        result["failures"] += 1


def import_conversations(store, path: Path) -> dict:
    """Capture locally exported turns and report coverage across all supported documents."""
    result = dict(added=0, duplicates=0, skipped=0, failures=0, earliest=None,
                  latest=None, uncertain=0, format="unknown", conversations=0)
    formats = set()
    for data in _documents(path, result):
        for provider, conversation, records in _groups(data):
            if _capture(store, provider, conversation, records, result):
                formats.add(provider)
    if formats:
        result["format"] = next(iter(formats)) if len(formats) == 1 else "mixed"
    return result
