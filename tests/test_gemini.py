import json
from pathlib import Path
import tempfile
import unittest

from engram.gemini import import_gemini
from engram.library import Library
from engram.store import Store


class GeminiTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.store = Store(self.base / "engram.db")
        self.addCleanup(self.store.close)

    def load(self, records, filename="activity.json"):
        path = self.base / filename
        original = json.dumps(records, ensure_ascii=True)
        path.write_text(original, encoding="utf-8-sig")
        result = import_gemini(self.store, path)
        self.assertEqual(path.read_text(encoding="utf-8-sig"), original)
        return result

    def test_activity_deduplicates_after_reorder_and_rename(self):
        records = [
            {"title": "Prompted  Idea: build a reading list", "time": "2025-04-03T03:02:01Z"},
            {"title": "İstemde bulunuldu: Çevrimdışı çalışma", "time": "2025-04-01T01:00:00+03:00"},
            {"title": "Prompted  Idea: build a reading list", "time": "2025-04-04T00:00:00Z"},
            {"title": "İstem gönderildi: Daha sonra", "time": "2025-04-02"},
            {"title": "Prompted Unknown date", "time": "not a date"},
            {"title": "Visited Gemini", "time": "2025-04-06T00:00:00Z", "details": ["Idea: ignore this"]},
            {"title": "Prompted "},
        ]
        self.assertEqual(self.load(records), dict(
            added=5, duplicates=0, skipped=2, failures=0, uncertain=2,
            earliest="2025-03-31T22:00:00+00:00", latest="2025-04-04T00:00:00+00:00",
        ))
        before = self.store.revisions()
        self.assertEqual(sum(r["body"] == " Idea: build a reading list" for r in before), 2)
        self.assertEqual(sum(r["uncertain"] for r in before), 2)
        self.assertIn("Çevrimdışı çalışma", {r["body"] for r in before})
        self.assertIn("2025-04-02", {r["written"] for r in before})
        again = self.load(list(reversed(records)), "renamed.json")
        self.assertEqual((again["added"], again["duplicates"], again["uncertain"]), (0, 5, 2))
        self.assertEqual(self.store.revisions(), before)

    def test_matching_inbox_and_gemini_ideas_have_independent_evidence(self):
        lib = Library(self.store)
        idea = "Idea: add a reading list"
        inbox = self.store.capture("idea.md", idea, root=str(self.base), written="2025-04-01")
        lib.queue_local(inbox, [dict(title="reading list", kind="idea", state="suggested",
                                     quote=idea, project_id=None)])
        item = lib.accept(next(iter(lib.proposals)))
        result = self.load({"conversations": [
            {"messages": [
                {"role": "user", "content": idea, "timestamp": "2025-04-02T00:00:00Z"},
                {"role": "model", "content": "Decision: replace the website"},
                {"role": "assistant", "content": idea},
                {"role": "system", "content": "Idea: archive the website"},
                {"title": "Prompted Decision: close the website"},
            ], "summary": "Decision: redesign the website"},
            {"type": "digest", "messages": [{"role": "user", "content": "Decision: delete the website"}]},
        ]})
        self.assertEqual((result["added"], result["skipped"]), (3, 3))
        # The imported user message can be attached by hand. A copy must
        # never count as a second independent preference or new memory.
        copy = next(r for r in self.store.revisions() if r["speaker"] == "user" and r["id"] != inbox)
        lib.manual("reading list", "idea", "suggested", None, item_id=item, revision_id=copy["id"], quote=idea)
        self.assertEqual(len(lib.items), 1)
        self.assertEqual({e["revision_id"] for e in lib.items[item]["evidence"]},
                         {inbox, copy["id"]})
        gemini = copy
        self.assertTrue(gemini["path"].startswith("gemini://"))
        self.assertEqual(len([r for r in self.store.revisions() if r["speaker"] == "assistant"]), 2)

    def test_bad_files_and_bad_records_report_failures(self):
        path = self.base / "activity.json"
        self.assertEqual(import_gemini(self.store, path)["failures"], 1)
        path.write_text("broken JSON", encoding="utf-8")
        self.assertEqual(import_gemini(self.store, path)["failures"], 1)
        result = self.load([{"role": "user", "content": "\ud800"}, {"title": "Prompted Common text"}, 27])
        self.assertEqual((result["added"], result["skipped"], result["failures"]), (1, 1, 1))
