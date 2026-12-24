import tempfile
import unittest
from pathlib import Path

from engram.library import Library
from tests.classification_fixtures import legacy_review
from engram.store import Store


class ReviewSafetyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "library.db")
        self.addCleanup(self.store.close)
        self.library = Library(self.store)

    def propose(self, name, passage, written):
        revision_id = self.store.capture(name, passage, written=written)
        legacy_review(self.library)
        proposal, = (p for p in self.library.proposals.values() if p["revision_id"] == revision_id)
        return proposal

    def test_later_project_mention_preserves_review_correction_after_rebuild(self):
        self.library.project("Nimbos")
        first = self.propose("first.md", "Maybe add voice commands to Nimbos.", "2025-01-01")
        item_id = self.library.accept(first["id"], title="Hands-free input", project_id=None)

        self.library = Library(self.store)
        later = self.propose("later.md", "I postponed voice commands for Nimbos.", "2025-02-01")
        self.assertEqual(self.library.accept(later["id"]), item_id)

        rebuilt = Library(self.store)
        self.assertEqual(list(rebuilt.items), [item_id])
        item = rebuilt.items[item_id]
        self.assertEqual((item["title"], item["project_id"], item["kind"], item["state"]),
                         ("Hands-free input", None, "task", "postponed"))
        self.assertEqual([e["revision_id"] for e in item["evidence"]],
                         [first["revision_id"], later["revision_id"]])

    def test_older_mention_adds_evidence_without_overwriting_newer_state(self):
        self.library.project("Nimbos")
        recent = self.propose("recent.md", "I postponed voice commands for Nimbos.", "2025-03-01")
        item_id = self.library.accept(recent["id"])
        older = self.propose("older.md", "Maybe add voice commands to Nimbos.", "2025-01-01")
        self.assertEqual(self.library.accept(older["id"]), item_id)

        legacy_review(self.library, repeat=True)
        self.assertFalse(self.library.proposals)
        item = self.library.items[item_id]
        self.assertEqual(item["state"], "postponed")
        self.assertEqual([(e["revision_id"], e["quote"]) for e in item["evidence"]],
                         [(p["revision_id"], p["quote"]) for p in (older, recent)])

    def test_undo_requires_confirmation_for_later_accepted_evidence(self):
        first = self.propose("first.md", "Maybe add voice commands.", "2025-01-01")
        item_id = self.library.accept(first["id"])
        first_seq = self.library.history()[0]["seq"]
        later = self.propose("later.md", "I postponed voice commands.", "2025-02-01")
        self.assertEqual(self.library.accept(later["id"]), item_id)
        later_seq = self.library.history()[0]["seq"]
        independent = self.library.manual("Reading list", "idea", "suggested", None)

        self.assertIn(later_seq, self.library.dependents(first_seq))
        with self.assertRaises(ValueError):
            self.library.undo(first_seq)
        self.assertEqual(len(self.library.items[item_id]["evidence"]), 2)

        self.library.undo(first_seq, cascade=True)
        rebuilt = Library(self.store)
        self.assertEqual(list(rebuilt.items), [independent])
        self.assertIn(first["id"], rebuilt.proposals)

    def test_dismissed_passage_stays_dismissed_when_imported_with_an_older_date(self):
        rejected = self.propose("first.md", "Idea: add a reading list", "2025-02-01")
        self.library.dismiss(rejected["id"])
        self.library = Library(self.store)

        self.store.capture("archive.md", "Idea: add a reading list\nIdea: add bookmarks",
                           root="archive", written="2024-01-01")
        legacy_review(self.library)
        legacy_review(self.library, repeat=True)
        proposal, = self.library.proposals.values()
        self.assertEqual(proposal["title"], "add bookmarks")

    def test_overlapping_project_names_leave_destination_for_review(self):
        self.library.project("Nimbos")
        mobile = self.library.project("Nimbos Mobile")
        proposal = self.propose("first.md", "Maybe add voice commands to Nimbos Mobile.", "2025-01-01")

        self.assertIsNone(proposal["project_id"])
        self.assertFalse(self.library.items)
        item_id = self.library.accept(proposal["id"], project_id=mobile)
        self.assertEqual(self.library.items[item_id]["project_id"], mobile)
