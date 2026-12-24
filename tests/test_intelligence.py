from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram import intelligence as ai, policy
from engram.library import Library
from engram.purge import purge
from engram.recovery import restore_checked
from engram.store import Store


class IntelligenceTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.home = Path(work.name)
        self.store = Store(self.home / "engram.sqlite")
        self.addCleanup(self.store.close)
        self.lib = Library(self.store)
        self.path = ai.vector_path(self.store)

    def test_vector_only_hits_respect_dates_source_project_and_quotes(self):
        project = self.lib.project("Cedar")
        rid = self.store.capture("a.md", "A completely unrelated phrase", written="2025-04-03")
        self.lib.manual("Idea", "idea", "suggested", project, revision_id=rid, quote="unrelated")
        hits = [("r:" + rid, 2, .82), ("r:missing", 3, .99)]
        matches = ai.search_results(self.lib, "acoustic", project=project, semantic=hits)
        self.assertEqual(matches[0]["passage"], "completely unrelated phrase")
        for options in (dict(source="b.md"), dict(since="2025-05-01"), dict(until="2025-03-05"),
                        dict(project="missing")):
            self.assertFalse(ai.search_results(self.lib, "acoustic", semantic=hits, **options))
        self.assertFalse(ai.search_results(self.lib, '"acoustic"', semantic=hits))

    def test_cards_and_long_document_diversity(self):
        key = self.lib.project("Processor", "Speech recognition in Turkish")
        self.store.capture("other", "Turkish notes\n" * 15)
        rows = ai.search_results(self.lib, "Turkish speech recognition")
        self.assertEqual(rows[0]["id"], "p:" + key)
        self.assertFalse(rows[1].get("card"))

    @patch("engram.local_model.embed", side_effect=lambda texts: [[1, 0] for _ in texts])
    def test_batch_resume_reads_only_pending_text(self, embed):
        for n in range(4):
            self.store.capture(str(n), f"Passage {n}")
        args = self.store.path, self.path, {"p:cedar": "Cedar"}
        stats = ai.index_batch(*args, reconcile=True, limit=2)
        self.assertEqual(stats["pending"], 3)
        with patch.object(ai.VectorIndex, "reconcile", side_effect=AssertionError):
            stats = ai.index_batch(*args, reconcile=False)
        self.assertEqual(stats["indexed"], 5)
        self.assertEqual(embed.call_count, 2)
        self.assertEqual(ai.index_batch(*args, reconcile=True)["pending"], 0)
        self.assertEqual(embed.call_count, 2)

    def test_browsing_recent_passages_does_not_build_a_full_search_index(self):
        self.store.capture("one", "Older passage", written="2024-01-01")
        rid = self.store.capture("two", "New\nSecond", written="2025-01-01")
        self.assertEqual([r["passage"] for r in self.store.find(limit=2)], ["New", "Second"])
        self.assertEqual(len(self.store.find(source="one", until="2024-01-01")), 1)
        self.assertEqual(len(self.store.find(ids={rid}, since="2025-01-01")), 2)
        self.assertIsNone(self.store.index)
        self.assertTrue(self.store.find("Older"))

    def test_model_output_only_enters_review_and_replay_never_infers(self):
        quote = "Idea: color palette editor"
        rid = self.store.capture("user.md", quote)
        assistant = self.store.capture("bot.md", quote, root="chat", speaker="assistant")
        sensitive = self.store.capture("secret.md", "password: invented")
        self.assertTrue(self.lib.prompt(assistant)[1]["windows"])
        self.assertFalse(self.lib.prompt(sensitive)[1]["windows"])
        selected, context = self.lib.prompt()
        self.assertEqual(selected, rid)
        self.assertEqual(context["windows"][0]["passages"][0]["text"], quote)
        suggestion = dict(title="color palette editor", kind="idea", state="suggested",
                          project_id=None, quote=quote)
        with self.assertRaises(ValueError):
            self.lib.queue_local(assistant, [suggestion])
        with self.assertRaises(ValueError):
            self.lib.queue_local(rid, [dict(suggestion, quote="fabricated")])
        self.assertEqual(self.lib.queue_local(rid, [suggestion]), 1)
        self.assertFalse(self.lib.items)
        proposal, = self.lib.proposals.values()
        self.assertIsNone(policy.classify(self.lib, proposal))
        with patch("engram.local_model.suggest", side_effect=AssertionError):
            self.assertEqual(Library(self.store).proposals, self.lib.proposals)
        self.lib.dismiss(proposal["id"])
        self.assertEqual(self.lib.queue_local(rid, [suggestion]), 0)

    def test_unchanged_passages_are_retained_as_context(self):
        first = self.store.capture("one.md", "First.\nSecond.")
        self.lib.queue_local(first, [])
        later = self.store.capture("one.md", "First.\nThird.")
        selected, context = self.lib.prompt()
        self.assertEqual(selected, later)
        self.assertEqual([(p["text"], p["new"]) for p in context["windows"][0]["passages"]],
                         [("First.", False), ("Third.", True)])

    @patch("engram.local_model.embed", side_effect=lambda texts: [[0.3, 0.4] for _ in texts])
    def test_purge_restore_and_reindex(self, embed):
        self.store.capture("one", "First passage")
        self.store.backup(self.home / "backup.db")
        self.store.capture("two", "Second passage")
        self.assertEqual(ai.synchronize(self.path, ai.snapshot(self.lib))["indexed"], 2)
        purge(self.lib, self.store.revisions()[0]["source_id"], self.home / "Views")
        with closing(sqlite3.connect(self.path)) as index:
            self.assertEqual(index.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 0)
        self.assertEqual(ai.synchronize(self.path, ai.snapshot(self.lib))["indexed"], 1)
        restore_checked(self.store, self.home / "backup.db")
        with closing(sqlite3.connect(self.path)) as index:
            self.assertEqual(index.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 0)
