from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram import local_model, model_settings, preferences
from engram.library import Library
from engram.store import Store
from engram.work_queue import PREFERENCES, WorkQueue


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "engram.sqlite")
        self.addCleanup(self.store.close)
        self.library = Library(self.store)

    def approved(self, path, written, quote, *, thread=None):
        rid = self.store.capture(path, quote, written=written, uncertain=False, thread=thread)
        self.library.queue_local(rid, [dict(title=quote, quote=quote, kind="note", state="mentioned", project_id=None)])
        proposal = next(p["id"] for p in self.library.proposals.values() if p["revision_id"] == rid)
        return rid, self.library.accept(proposal)

    def test_bilingual_choices_keep_evidence_and_withdraw_when_source_is_forgotten(self):
        old, item = self.approved("older.md", "2025-03-01", "I started my work at seven in the morning.")
        current, _ = self.approved("newer.md", "2025-03-05", "Bugün sabah erkenden çalışmaya başladım.")
        _, context = preferences.prompt(self.library, current, model_settings.DEFAULT)
        queue = WorkQueue(self.store)
        claimed = [queue.claim() for _ in range(4)]
        job = next(claim for claim in claimed if claim.revision_id == current and claim.operation == PREFERENCES)
        with patch.object(local_model, "chat", return_value={
                "choices": [{"choice": "morning_work", "evidence": [1, 2]}]}):
            proposals = preferences.suggest(context, model_settings.DEFAULT)
        self.assertEqual(self.library.queue_local(current, proposals, context=context, review_only=True,
                         completion=lambda db: queue.complete(db, job)), 1)
        self.assertIn(item, self.library.items)
        proposal_id, = self.library.proposals
        self.assertEqual(self.library.proposals[proposal_id]["strength"], "inferred")
        preference = self.library.accept(proposal_id)
        saved = self.library.items[preference]
        self.assertEqual(saved["title"], "Usually works in the morning")
        self.assertEqual({p["revision_id"] for p in saved["evidence"]}, {old, current})
        self.assertTrue(self.library.safe_item(saved))
        support, = self.library.items[item]["evidence"]
        self.store.forget_span(old, support["start"], support["end"])
        self.assertFalse(self.library.safe_item(saved))
        self.assertFalse(preferences.supported(self.library, saved))

    def test_copies_and_sibling_turns_are_not_independent_observations(self):
        _, item = self.approved("turn-1.md", "2025-04-01", "I choose dark mode in my editor.",
                                thread=("common", "first", ""))
        current, _ = self.approved("turn-2.md", "2025-04-02", "I use dark mode for my work.",
                                    thread=("common", "branch", "first"))
        self.assertIsNone(preferences.prompt(self.library, current, model_settings.DEFAULT))
        copied = self.store.capture("copy.md", "I choose dark mode in my editor.", root="mirror", written="2025-04-03",
                                    uncertain=False)
        self.library.manual("Copied choice", "note", "mentioned", None, revision_id=copied,
                            quote=self.library.items[item]["evidence"][0]["quote"])
        # It may be compared with the independent direct wording on the second turn.
        # Exact repeats can never furnish two observations by themselves.
        self.library.undo(next(e["seq"] for e in self.library.events if any(
            proof["revision_id"] == current for v in e["data"].get("items", {}).values() if v
            for proof in v.get("evidence", ()))))
        self.assertIsNone(preferences.prompt(self.library, copied, model_settings.DEFAULT))

    def test_unlisted_claim_and_unrelated_current_record_are_rejected(self):
        self.approved("older.md", "2025-03-01", "I use keyboard shortcuts in the editor.")
        current, _ = self.approved("newer.md", "2025-03-05", "I triggered the search using a shortcut.")
        _, context = preferences.prompt(self.library, current, model_settings.DEFAULT)
        for raw in ({"choice": "inferred_health_condition", "evidence": [1, 2]},
                    {"choice": "keyboard_navigation", "evidence": [2, 99]}):
            with self.subTest(raw=raw), patch.object(local_model, "chat", return_value={"choices": [raw]}):
                with self.assertRaises(local_model.ModelError):
                    preferences.suggest(context, model_settings.DEFAULT)
        self.assertFalse(self.library.proposals)


if __name__ == "__main__":
    unittest.main()
