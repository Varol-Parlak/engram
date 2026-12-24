from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from engram import policy
from engram.library import Library
from engram.store import Store, restore
from tests.classification_fixtures import submit


class AutomationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.store = Store(self.base / "library.db")
        self.addCleanup(self.store.close)
        self.library = Library(self.store)

    def capture(self, title, *, review_only=False, **fields):
        location = f"capture-{len(self.library.events)}"
        rid = self.store.capture(location + ".md", title, root=location,
                                 written="2025-02-01", uncertain=False)
        self.assertIsNotNone(rid)
        submit(self.library, rid, dict(title=title, quote=title, **fields), review_only=review_only)
        return next((p for p in self.library.proposals.values() if p["revision_id"] == rid), None)

    def review_ideas(self, count, *, wrong=0):
        for number in range(count):
            proposal = self.capture(f"sample topic {len(self.library.events)}")
            if number < wrong:
                self.library.dismiss(proposal["id"])
            else:
                self.library.accept(proposal["id"])

    def test_threshold_explicit_opt_in_and_automatic_undo(self):
        self.review_ideas(99, wrong=2)
        self.assertEqual(policy.stats(self.library, "memory_create"),
                         dict(reviewed=99, wrong=2, eligible=False, enabled=False))
        with self.assertRaises(ValueError):
            policy.enable(self.library, "memory_create", True)
        self.review_ideas(1)
        self.assertEqual(policy.run(self.library), 0)
        policy.enable(self.library, "memory_create", True)
        self.assertIsNone(self.capture("color palette generator"))
        event = self.library.history()[0]
        self.assertEqual(event["action"], "Auto add")
        self.assertEqual(policy.stats(self.library, "memory_create"),
                         dict(reviewed=100, wrong=2, eligible=True, enabled=True))
        self.library.undo(event["seq"])
        self.assertFalse(any(i["title"] == "color palette generator" for i in self.library.items.values()))
        self.assertEqual(policy.run(self.library), 0)
        self.assertIsNone(self.capture("color palette generator"))

        proposal = self.capture("A review-only capture", review_only=True)
        self.library.dismiss(proposal["id"])
        self.assertEqual(policy.stats(self.library, "memory_create"),
                         dict(reviewed=101, wrong=3, eligible=False, enabled=False))
        self.library.undo(self.library.history()[0]["seq"])
        self.assertEqual(policy.stats(self.library, "memory_create"),
                         dict(reviewed=100, wrong=2, eligible=True, enabled=False))

    def test_restore_resets_permission_and_preserves_review_history(self):
        self.review_ideas(100)
        policy.enable(self.library, "memory_create", True)
        backup = self.base / "backup.db"
        self.store.backup(backup)
        restore(backup, self.base / "restored.db")
        restored = Store(self.base / "restored.db")
        self.addCleanup(restored.close)
        self.assertEqual(policy.stats(Library(restored), "memory_create"),
                         dict(reviewed=100, wrong=0, eligible=True, enabled=False))

    def test_automatic_completion_undo_keeps_a_manual_rename(self):
        title = "Test the sync queue"
        first = self.store.capture("first.md", title, written="2025-01-01", uncertain=False)
        task = self.library.manual(title, "task", "open", None, revision_id=first, quote=title)
        second = self.store.capture("verified.md", f"{title} completed successfully.",
                                    written="2025-02-01", uncertain=False)
        allowed = dict(enabled=True)
        with patch("engram.policy.stats", return_value=allowed):
            submit(self.library, second, dict(quote=f"{title} completed successfully.", title=title,
                                              target_id=task, kind="task", state="done", action="update",
                                              strength="verified", role="verification"))
        self.assertEqual(self.library.items[task]["state"], "done")
        sequence = self.library.history()[0]["seq"]
        self.library.manual("Check synchronization", "task", "done", None, item_id=task)
        self.assertFalse(self.library.undo_preview(sequence)["dependent"])
        self.library.undo(sequence)
        restored = Library(self.store)
        self.assertEqual((restored.items[task]["title"], restored.items[task]["state"]),
                         ("Check synchronization", "open"))
        self.assertEqual([e["revision_id"] for e in restored.items[task]["evidence"]], [first])

    def test_durable_completion_and_automatic_changes_rollback_together(self):
        rid = self.store.capture("first.md", "Write a test", written="2025-01-01", uncertain=False)
        def failed_commit(db):
            db.execute("INSERT INTO settings VALUES ('example_atomicity','1')")
            raise ValueError("The job claim changed.")
        with patch("engram.policy.stats", return_value=dict(enabled=True)):
            with self.assertRaisesRegex(ValueError, "job claim"):
                submit(self.library, rid, dict(quote="Write a test", title="Write a test"), completion=failed_commit)
        self.assertFalse(self.library.items)
        self.assertFalse(self.library.proposals)
        self.assertIsNone(self.store.get("example_atomicity"))
        with patch("engram.policy.stats", return_value=dict(enabled=True)):
            submit(self.library, rid, dict(quote="Write a test", title="Write a test"),
                   completion=lambda db: db.execute("INSERT INTO settings VALUES ('example_atomicity','1')"))
        self.assertTrue(self.library.items)
        self.assertEqual(self.store.get("example_atomicity"), 1)

    def test_unfiled_create_reviews_cannot_unlock_project_routing(self):
        pid = self.library.project("Cedar")
        with patch("engram.policy.stats", return_value=dict(enabled=True)):
            proposal = self.capture("Possible map editor", project_id=pid)
        self.assertIn(proposal["id"], self.library.proposals)
        self.assertFalse(self.library.items)

    def test_create_permission_leaves_commitments_and_links_for_review(self):
        with patch("engram.policy.stats", return_value={"enabled": True}):
            decision = self.capture("Choose the release date", kind="decision", state="decided", role="adoption")
            task = self.capture("Build the release package", kind="task", state="open")
        self.assertIsNotNone(decision)
        self.assertIsNotNone(task)
        self.assertFalse(self.library.items)
