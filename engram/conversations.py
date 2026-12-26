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

from .gemini import _message as _activity_message, _written, activity_prompt, activity_reply, activity_thread
from .json_stream import ExportReader
from .store import digest


_MAX_JSON = 4 * 1024**3
_MAX_EXPANDED = 4 * 1024**3
_MAX_ZIP = 2 * 1024**3
_MAX_DIRECTORY = 16 * 1024**2
_MAX_MEMBERS = 50_000
_MEMBER = re.compile(r"(?:conversations?(?:[-_]\d+)?|(?:gemini[ -])?activity|my activity|etkinliğim)\.json$", re.I)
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


def _kind(record):
    item = _object(record)
    if not _excluded(item):
        if isinstance(item.get("mapping"), dict):
            return "chatgpt"
        if isinstance(item.get("chat_messages"), list):
            return "claude"
        if isinstance(item.get("messages"), list):
            return "role messages"
        if "role" in item:
            return "flat"
        if activity_prompt(item) is not None:
            return "gemini"
    return "skip"


def _inspect(stream):
    """Validate through EOF (including ZIP CRC) before writing any part of a member."""
    reader = ExportReader(stream, _MAX_JSON)
    kinds = defaultdict(set)
    for section, record in reader.records():
        kinds[section].add(_kind(record))
    selected = None
    if not _excluded(reader.root):
        selected = next((key for key in ("conversations", "activities") if key in reader.wrappers), None)
    return selected, kinds[selected]


def _activities(entries, include_skipped):
    for kind, item in entries:
        if kind == "gemini":
            reply = activity_reply(item)
            if not reply or activity_prompt(item).strip():
                yield "", item
            if reply:
                metadata = {key: item[key] for key in ("details", "time", "timestamp", "created_at", "create_time")
                            if key in item}
                yield "", dict(metadata, role="assistant", content=reply)
        elif kind == "skip" and include_skipped:
            yield "", None


def _groups(stream, selected, present):

    def entries():
        stream.seek(0)
        for section, item in ExportReader(stream, _MAX_JSON).records():
            if section == selected:
                yield _kind(item), item

    # Most exports need one capture pass. Mixed files keep their original group
    # order and one continuous identity/occurrence counter per flat sequence.
    if present.intersection(("chatgpt", "claude", "role messages")):
        for provider, item in entries():
            if provider == "chatgpt":
                yield provider, item, _ordered_mapping(item["mapping"])
            elif provider in ("claude", "role messages"):
                key = "chat_messages" if provider == "claude" else "messages"
                yield provider, item, (("", message) for message in item[key])
    if "flat" in present:
        yield "role messages", {}, (("", item) for kind, item in entries() if kind in ("flat", "skip"))
    if "gemini" in present or ("skip" in present and "flat" not in present):
        yield "gemini", None, _activities(entries(), "flat" not in present)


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


def _capture(store, provider, conversation, records, result, activity_threads):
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
                if turn_id:
                    identity = _key(provider, turn_id, 0)
                else:
                    signature = _key(speaker, written, body)
                    occurrences[signature] += 1
                    identity = _key(provider, signature, occurrences[signature])
            else:
                identity = _key(provider, thread_key, turn_id or position)
            if conversation is None:
                path = origin = f"gemini://activity/{identity}"
                chat = activity_thread(record)
                if chat:
                    # Takeout identifies the chat, but supplies no turn numbers or parent links.
                    activity_threads.add(chat)
                    origin = f"gemini://conversation/{chat}#activity"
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


def _check_zip(stream):
    # Bound the central directory before ZipFile allocates its entries.
    size = stream.seek(0, 2)
    if size > _MAX_ZIP:
        raise ValueError("Archive exceeds the import limit")
    # Include the ZIP64 locator even when the comment occupies all 65,535 bytes.
    stream.seek(max(0, size - 65577))
    tail = stream.read(65577)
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
                if path.stat().st_size > _MAX_JSON:
                    raise ValueError("Conversation JSON exceeds the import limit")
                yield stream
                return
            _check_zip(stream)
            with ZipFile(stream) as archive:
                members = archive.infolist()
                if len(members) > _MAX_MEMBERS:
                    raise ValueError("Archive has too many members")
                candidates = []
                for member in members:
                    parts = re.split(r"[/\\]", member.filename)
                    if not _MEMBER.fullmatch(parts[-1]):
                        continue
                    # Multi-product Takeout archives repeat the same filename for each service.
                    if (len(parts) >= 3 and parts[-3].casefold() in ("my activity", "etkinliğim")
                            and not parts[-2].casefold().startswith("gemini")):
                        continue
                    candidates.append(member)
                if not candidates:
                    result["failures"] += 1
                    result["error"] = ("No supported chat JSON found in the ZIP. For Gemini, export "
                                       "My Activity → Gemini Apps in JSON format with Google Takeout.")
                    return
                if sum(member.file_size for member in candidates) > _MAX_EXPANDED:
                    raise ValueError("Archive exceeds the expanded JSON limit")
                for member in candidates:
                    try:
                        if member.file_size > _MAX_JSON:
                            raise ValueError("Conversation JSON exceeds the import limit")
                        with archive.open(member) as document:
                            yield document
                    except _READ_ERRORS:
                        result["failures"] += 1
    except _READ_ERRORS:
        result["failures"] += 1


def import_conversations(store, path: Path) -> dict:
    """Capture locally exported turns and report coverage across all supported documents."""
    result = dict(added=0, duplicates=0, skipped=0, failures=0, earliest=None,
                  latest=None, uncertain=0, format="unknown", conversations=0)
    formats = set()
    activity_threads = set()
    for stream in _documents(path, result):
        try:
            selected, present = _inspect(stream)
        except _READ_ERRORS:
            result["failures"] += 1
            continue
        with store.capture_batch():
            try:
                for provider, conversation, records in _groups(stream, selected, present):
                    if _capture(store, provider, conversation, records, result, activity_threads):
                        formats.add(provider)
            except _READ_ERRORS:
                # A file can disappear during the second pass. Keep completed
                # turns in the current batch consistent with the reported count.
                result["failures"] += 1
    result["conversations"] += len(activity_threads)
    if formats:
        result["format"] = next(iter(formats)) if len(formats) == 1 else "mixed"
    return result
