import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from engram.conversations import import_conversations
from engram.gemini import import_gemini
from engram.store import Store


class ConversationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.store = Store(self.base / "engram.db")
        self.addCleanup(self.store.close)

    def source(self, data, name="conversations.json"):
        path = self.base / name
        path.write_text(json.dumps(data), encoding="utf-8-sig")
        return path

    def revisions(self):
        return [dict(row) for row in self.store.db.execute("SELECT * FROM revisions ORDER BY rowid")]

    def test_chatgpt_keeps_all_branches_and_turn_identity_across_exports(self):
        def node(parent, role, body, time, **attributes):
            return {"parent": parent, "message": {"author": {"role": role},
                    "content": {"content_type": "text", "parts": [body]},
                    "create_time": time, **attributes}}

        thread = {"id": "example-thread", "title": "Reading list", "current_node": "answer",
                  "mapping": {
                      "alternate": node("prompt", "assistant", "Same reply", 1735689602),
                      "prompt": node("root", "user", "Create a reading list", 1735689600),
                      "answer": node("prompt", "assistant", "Same reply", 1735689601),
                      "root": {"parent": None, "message": None},
                      "tool": node("answer", "tool", "Tool output", 1735689603),
                      "summary": node("answer", "assistant", "Summary", 1735689604, type="summary"),
                      "hidden": node("answer", "assistant", "Internal text", 1735689605,
                                     metadata={"is_visually_hidden_from_conversation": True}),
                      "call": node("answer", "assistant", "Call arguments", 1735689606,
                                   recipient="tools.example"),
                  }}
        old_export = self.source([thread])
        self.assertEqual(import_conversations(self.store, old_export), dict(
            format="chatgpt", conversations=1, added=3, duplicates=0, skipped=4, failures=0,
            uncertain=0, earliest="2025-01-01T00:00:00+00:00", latest="2025-01-01T00:00:02+00:00",
        ))
        prompt, answer, alternate = self.revisions()
        self.assertEqual([row["speaker"] for row in (prompt, answer, alternate)],
                         ["user", "assistant", "assistant"])
        self.assertNotEqual(answer["source_id"], alternate["source_id"])
        self.assertIn("example-thread/Reading%20list#turn-", answer["origin"])

        thread["title"] = "Updated reading list"
        thread["mapping"]["answer"]["message"]["content"]["parts"] = ["Updated reply"]
        thread["mapping"] = dict(reversed(list(thread["mapping"].items())))
        new_export = self.source({"conversations": [thread]}, "copy.json")
        edited = import_conversations(self.store, new_export)
        self.assertEqual((edited["added"], edited["duplicates"]), (1, 2))
        latest = self.revisions()[-1]
        self.assertEqual(latest["source_id"], answer["source_id"])
        self.assertIn("Updated%20reading%20list", latest["origin"])
        self.assertEqual(import_conversations(self.store, old_export)["added"], 0)
        self.assertEqual(import_conversations(self.store, new_export)["added"], 0)

    def test_claude_zip_reads_nested_members_and_skips_other_entries(self):
        export = {"uuid": "thread-42", "name": "Outline", "chat_messages": [
            {"uuid": "a", "sender": "human", "text": "Draft an outline",
             "created_at": "2025-01-01T01:00:00+01:00"},
            {"uuid": "b", "sender": "assistant", "content": [
                {"type": "thinking", "text": "Reasoning"},
                {"type": "text", "text": "First section"},
                {"type": "tool_use", "text": "Arguments"},
                {"type": "text", "text": "Second section"},
            ]},
            {"uuid": "c", "sender": "tool", "text": "Tool result"},
        ]}
        path = self.base / "archive.zip"
        with ZipFile(path, "w", ZIP_DEFLATED) as archive:
            archive.writestr("../../export/conversations.json", json.dumps([export]))
            archive.writestr("another/conversations-2.json", "malformed")
            archive.writestr("ignored.json", json.dumps([export]))
        original = path.read_bytes()
        result = import_conversations(self.store, path)
        self.assertEqual((result["format"], result["conversations"], result["added"], result["skipped"],
                          result["failures"], result["uncertain"]), ("claude", 1, 2, 1, 1, 1))
        self.assertEqual(result["earliest"], "2025-01-01T00:00:00+00:00")
        self.assertEqual([row["body"] for row in self.revisions()],
                         ["Draft an outline", "First section\nSecond section"])
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse((self.base / "export").exists())

    def test_role_labeled_turns_keep_duplicates_across_distinct_turns_and_legacy(self):
        repeated = {"role": "user", "content": "Repeat this turn"}
        first = dict(repeated, id="first")
        second = dict(repeated, id="second")
        third = {"id": "third", "role": "model", "content": "Model reply"}
        import_gemini(self.store, self.source([first], "legacy.json"))
        thread = {"title": "Thread", "id": "thread", "messages": [first, second, third]}
        result = import_conversations(self.store, self.source(thread))
        self.assertEqual((result["format"], result["conversations"], result["added"],
                          result["duplicates"]), ("role messages", 1, 2, 1))
        thread["messages"] = [second, first, third]
        renamed = self.source(thread, "renamed.json")
        self.assertEqual(import_conversations(self.store, renamed)["duplicates"], 3)
        self.assertEqual(sum(row["body"] == repeated["content"] for row in self.revisions()), 2)

    def test_gemini_activity_compatibility_and_undated_repetitions(self):
        item = {"title": "İstemde bulunuldu: Tekrarla"}
        import_gemini(self.store, self.source([item], "old.json"))
        records = [item, {"title": "Visited Gemini"}, item,
                   {"title": "Prompted Later", "time": "2025-01-02"},
                   {"type": "digest", "title": "Prompted Summary"}]
        result = import_conversations(self.store, self.source({"activities": records}))
        self.assertEqual((result["format"], result["conversations"], result["added"],
                          result["duplicates"], result["skipped"], result["uncertain"]),
                         ("gemini", 0, 2, 1, 2, 3))
        result = import_conversations(self.store, self.source(list(reversed(records)), "copy.json"))
        self.assertEqual((result["added"], result["duplicates"]), (0, 3))

    def test_flat_explicit_messages_deduplicate_after_reordering(self):
        records = [{"role": "user", "id": "a", "content": "Prompt"},
                   {"role": "assistant", "content": "Reply"},
                   {"role": "assistant", "content": "Reply"}]
        result = import_conversations(self.store, self.source(records))
        self.assertEqual((result["added"], result["duplicates"]), (3, 0))
        result = import_conversations(self.store, self.source(records[::-1], "copy.json"))
        self.assertEqual((result["added"], result["duplicates"]), (0, 3))

    def test_bounds_and_unreadable_exports_report_failures(self):
        data = [{"role": "user", "content": "Example prompt"}]
        path = self.source(data)
        with patch("engram.conversations._MAX_JSON", 8):
            self.assertEqual(import_conversations(self.store, path)["failures"], 1)
        path = self.base / "conversations.zip"
        with ZipFile(path, "w", ZIP_DEFLATED) as archive:
            archive.writestr("conversations.json", json.dumps(data))
        for limit in ("_MAX_EXPANDED", "_MAX_DIRECTORY", "_MAX_MEMBERS", "_MAX_ZIP"):
            with self.subTest(limit=limit), patch(f"engram.conversations.{limit}", 0):
                self.assertEqual(import_conversations(self.store, path)["failures"], 1)
        path.write_bytes(b"PK invalid archive")
        self.assertEqual(import_conversations(self.store, path)["failures"], 1)
        self.assertEqual(self.revisions(), [])
