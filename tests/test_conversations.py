from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from engram.conversation_catalog import _catalog
from engram.conversations import import_conversations
from engram.gemini import import_gemini
from engram.json_stream import ExportReader
from engram.store import Store
from engram.threads import branch_context, get_thread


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

    def test_turkish_takeout_keeps_prompt_and_reply_together_in_chronological_order(self):
        chat = "https://gemini.google.com/app/0123456789abcdef"
        records = [
            {"title": "İkinci soru sorgusuna yanıt istendi", "time": "2026-01-02T01:00:00Z",
             "details": [{"url": chat + "?source=test"}],
             "safeHtmlItem": [{"html": "<p>İkinci <b>yanıt</b></p><script>hidden</script>"}]},
            {"title": "Önceki geri bildirim temizlendi.", "safeHtmlItem": [{"html": "Not a reply"}]},
            {"title": "İlk\nsoru sorgusuna yanıt istendi", "time": "2026-01-01T01:00:00Z",
             "details": [{"url": chat}],
             "safeHtmlItem": [{"html": "<p>A &amp; B<br>C</p><pre>x &lt; y\n  z</pre>"},
                              {"html": "<a href='https://example.org'>Link</a>"}]},
        ]
        path = self.base / "takeout.zip"
        with ZipFile(path, "w", ZIP_DEFLATED) as archive:
            archive.writestr("Takeout/Etkinliğim/Gemini Uygulamaları/Etkinliğim.json",
                             json.dumps(records, ensure_ascii=False))
            archive.writestr("Takeout/Etkinliğim/Search/Etkinliğim.json", '[{"title":"Prompted unrelated"}]')
            archive.writestr("Takeout/Etkinliğim/Gemini Uygulamaları/attachment.zip", "ignored")
        result = import_conversations(self.store, path)
        self.assertEqual((result["format"], result["added"], result["conversations"],
                          result["skipped"], result["failures"]), ("gemini", 4, 1, 1, 0))
        group, = _catalog(self.store).values()
        self.assertFalse(group.activity)
        self.assertEqual((group.title, group.provider), ("İlk soru", "Gemini"))
        self.assertEqual([(n, row["speaker"], row["body"]) for n, row in group.turns], [
            (1, "user", "İlk\nsoru"), (2, "assistant", "A & B\nC\nx < y\n  z\n\nLink"),
            (3, "user", "İkinci soru"), (4, "assistant", "İkinci yanıt")])
        self.assertEqual([r["id"] for r in get_thread(self.store, group.turns[-1][1]["id"])],
                         [r["id"] for _, r in group.turns])
        again = import_conversations(self.store, self.source(records[::-1], "Etkinliğim.json"))
        self.assertEqual((again["added"], again["duplicates"]), (0, 4))

    def test_takeout_attachment_only_prompt_and_ambiguous_chat_links(self):
        data = [{"title": " sorgusuna yanıt istendi", "time": "2026-01-01T00:00:00Z",
                 "details": [{"url": "https://gemini.google.com/app/" + digit * 16} for digit in "12"],
                 "safeHtmlItem": [{"html": "<p>A reply to an attachment</p>"}]},
                {"title": "Prompted Explain", "safeHtmlItem": [{"html": "<img src='unused'>"}]}]
        result = import_conversations(self.store, self.source(data))
        self.assertEqual((result["added"], result["failures"], result["conversations"]), (2, 0, 0))
        self.assertEqual([(row["speaker"], row["body"]) for row in self.revisions()],
                         [("assistant", "A reply to an attachment"), ("user", "Explain")])

    def test_archive_without_chat_json_gives_actionable_error(self):
        path = self.base / "takeout.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr("Takeout/My Activity/Gemini Apps/My Activity.html", "unsupported")
        result = import_conversations(self.store, path)
        self.assertEqual((result["added"], result["failures"]), (0, 1))
        self.assertIn("No supported chat JSON", result["error"])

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

    def test_streaming_reads_before_eof_and_preserves_split_utf8_and_numbers(self):
        first = {"title": 'Şişli 🎙️ "quoted" \\ \n ]},[', "timestamp": 1.23e-15}
        raw = json.dumps({"conversations": [first, {"id": "second" * 100}]},
                         ensure_ascii=False).encode("utf-8-sig")
        with patch("engram.json_stream._CHUNK", 1):
            stream = BytesIO(raw)
            records = ExportReader(stream, len(raw)).records()
            self.assertEqual(next(records), ("conversations", first))
            self.assertLess(stream.tell(), len(raw))
            self.assertEqual(next(records)[1]["id"], "second" * 100)
            self.assertEqual(list(records), [(None, {})])
            numbers = b" [12, -3.4e+11, 5e-08] \r\n"
            self.assertEqual([v for _, v in ExportReader(BytesIO(numbers), len(numbers)).records()],
                             json.loads(numbers))
            with self.assertRaises(ValueError):
                list(ExportReader(BytesIO(raw), len(raw) - 1).records())

    def test_wrapper_selection_and_summary_are_independent_of_key_order(self):
        activity = {"title": "Prompted Should not be captured"}
        role = {"role": "user", "content": "Only this message"}
        wrapped = {"activities": [activity], "conversations": [role]}
        for data in (dict(wrapped, type="summary"), dict(wrapped, conversations=[]), []):
            result = import_conversations(self.store, self.source(data))
            self.assertEqual((result["added"], result["failures"]), (0, 0))
        self.assertEqual(import_conversations(self.store, self.source(wrapped))["added"], 1)
        self.assertEqual(self.revisions()[0]["body"], role["content"])

    def test_bad_suffix_or_entry_limit_does_not_import_a_document_prefix(self):
        path = self.base / "notes.json"
        turn = b'{"role":"user","content":"first"}'
        for suffix in (b',]', b'] trailing', b',', b']\xff', b',{"unfinished":'):
            with self.subTest(suffix=suffix):
                path.write_bytes(b"[" + turn + suffix)
                self.assertEqual(import_conversations(self.store, path)["failures"], 1)
                self.assertEqual(self.revisions(), [])
        with patch("engram.json_stream._MAX_VALUE", len(turn)):
            path.write_bytes(b"[" + turn + b',' + turn.replace(b"first", b"second") + b"]")
            self.assertEqual(import_conversations(self.store, path)["failures"], 1)
            self.assertEqual(self.revisions(), [])

    def test_numbered_zip_parts_keep_late_metadata_and_branches_across_reimport(self):
        def node(parent, role, body):
            return dict(parent=parent, message=dict(author=dict(role=role), content=dict(parts=[body])))

        thread = {"mapping": {"right": node("root", "assistant", "Right"),
                              "left": node("root", "assistant", "Left"),
                              "root": node(None, "user", "Question 🎤" * 100)},
                  "title": "Recording", "id": "thread", "current_node": "left"}
        path = self.base / "history.zip"
        with patch("engram.json_stream._CHUNK", 11):
            for attempt, head in enumerate(("left", "right")):
                thread["current_node"] = head
                with ZipFile(path, "w", ZIP_DEFLATED) as archive:
                    archive.writestr("folder/conversations-000.json", json.dumps([thread]))
                    archive.writestr("folder/conversations_001.json",
                                     '[{"role":"user","id":"extra","content":"Extra"}]')
                    archive.writestr("unused.png", b"not part of the history")
                report = import_conversations(self.store, path)
                self.assertEqual((report["added"], report["duplicates"], report["failures"]),
                                 (0, 4, 0) if attempt else (4, 0, 0))
                self.assertEqual(self.store.db.execute(
                    "SELECT message_id FROM conversation_heads").fetchone()[0], head)
                rows = self.revisions()
                self.assertEqual(rows[0]["body"], "Question 🎤" * 100)
                for reply in rows[1:3]:
                    self.assertEqual([r["id"] for r in branch_context(self.store, reply["id"])],
                                     [rows[0]["id"]])
                self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM ai_jobs").fetchone()[0], 4)

    def test_bad_zip_crc_does_not_save_prefix_or_block_other_members(self):
        path = self.base / "broken.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr("conversations.json", '[{"role":"user","content":"bad member"}]')
            archive.writestr("activity.json", '[{"title":"Prompted good member"}]')
        path.write_bytes(path.read_bytes().replace(b"bad member", b"BAD member"))
        report = import_conversations(self.store, path)
        self.assertEqual((report["failures"], report["added"]), (1, 1))
        self.assertEqual([r["body"] for r in self.revisions()], ["good member"])

    def test_mixed_flat_occurrences_span_chunks_and_database_batches(self):
        repeat = {"role": "user", "content": "repeat"}
        data = [repeat, {"title": "Prompted activity"}]
        data.extend({"role": "assistant", "content": "text", "id": str(i)} for i in range(300))
        data.extend([{"type": "digest"}, {"id": "one", "messages": [repeat]}, repeat])
        path = self.source(data)
        with patch("engram.json_stream._CHUNK", 19):
            result = import_conversations(self.store, path)
            self.assertEqual((result["added"], result["skipped"], result["conversations"],
                              result["format"], result["failures"]), (304, 1, 2, "mixed", 0))
            self.assertEqual(sum(row["body"] == "repeat" for row in self.revisions()), 3)
            self.assertEqual(import_conversations(self.store, path)["duplicates"], 304)

    def test_turn_failure_rolls_back_only_that_turn_and_its_job(self):
        self.store.db.execute("""CREATE TEMP TRIGGER fail_turn BEFORE INSERT ON revisions
                               WHEN NEW.body = 'bad' BEGIN SELECT RAISE(ABORT, 'bad'); END""")
        path = self.source([dict(role="user", content=body) for body in ("first", "bad", "last")])
        result = import_conversations(self.store, path)
        self.assertEqual((result["added"], result["failures"]), (2, 1))
        self.assertFalse(self.store.db.in_transaction)
        self.assertEqual([r["body"] for r in self.revisions()], ["first", "last"])
        for table in ("sources", "ai_jobs"):
            self.assertEqual(self.store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 2)
