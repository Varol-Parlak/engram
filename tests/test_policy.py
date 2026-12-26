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

    def test_organizer_files_backlog_and_new_claims_with_undo_and_restore(self):
        pid = self.library.project("Cedar", aliases=["Cedro"])
        self.capture("A map for Cedro", project_id=pid)
        self.capture("Unrelated idea", project_id=pid)
        self.capture("Check this manually", review_only=True)
        self.assertEqual(policy.set_organizing(self.library, True), 2)
        self.assertEqual({i["title"]: i["project_id"] for i in self.library.items.values()},
                         {"A map for Cedro": pid, "Unrelated idea": None})
        self.assertEqual(len(self.library.proposals), 1)
        self.assertEqual(policy.run(self.library), 0)
        self.assertIsNone(self.capture("Buy paint", kind="task", state="open"))
        self.assertEqual(self.library.history()[0]["actor"], "automation")
        self.library.undo(self.library.history()[0]["seq"])
        self.assertEqual(len(self.library.items), 2)
        self.assertTrue(policy.organizing(Library(self.store)))
        self.assertEqual(policy.stats(self.library, "memory_create")["reviewed"], 0)
        backup = self.base / "backup.db"
        self.store.backup(backup)
        restore(backup, self.base / "restored.db")
        restored = Store(self.base / "restored.db")
        self.addCleanup(restored.close)
        self.assertFalse(policy.organizing(Library(restored)))

    def test_organizer_keeps_uncertainty_changed_sources_and_conflicts_for_review(self):
        old = self.capture("Edit this note")
        self.store.capture("capture-0.md", "Newer text", root="capture-0")
        self.assertEqual(policy.set_organizing(self.library, True), 0)
        self.assertIn(old["id"], self.library.proposals)
        self.assertIsNotNone(self.capture("Check scope", uncertainty="unclear"))
        self.assertIsNotNone(self.capture("Reconsider", action="review"))
        self.assertIsNotNone(self.capture("Is this a task?", kind="task", state="open"))
        self.assertIsNotNone(self.capture("Potential preference", strength="inferred"))
        self.assertIsNotNone(self.capture("Counterexample", role="contradiction"))
        self.assertFalse(self.library.items)
        self.assertIsNone(self.capture("Test offline sync", kind="task", state="open"))
        task, = self.library.items.values()
        rid = self.store.capture("next.md", "Test offline sync finished", written="2025-04-01", uncertain=False)
        submit(self.library, rid, dict(title=task["title"], quote="Test offline sync finished",
               kind="task", state="done", action="update", strength="verified", role="verification",
               target_id=task["id"]))
        self.assertEqual(self.library.items[task["id"]]["state"], "open")
        self.assertTrue(any(p["revision_id"] == rid for p in self.library.proposals.values()))

    def test_organizer_groups_repeated_evidence_and_preserves_its_author(self):
        policy.set_organizing(self.library, True)
        for n, body in enumerate(("Try a map", "TRY A MAP", "Try a map in a different region")):
            rid = self.store.capture(f"reply-{n}", body, root=str(n), speaker="assistant")
            submit(self.library, rid, dict(title=body[:9], quote=body, strength="reported", role="proposal"))
        item, = self.library.items.values()
        self.assertEqual((item["speaker"], len(item["evidence"])), ("assistant", 2))
        self.assertEqual(len(self.library.proposals), 1)
        self.assertEqual(self.library.history()[0]["action"], "Auto attach")
        self.library.undo(self.library.history()[0]["seq"])
        self.assertEqual(len(self.library.items[item["id"]]["evidence"]), 1)

    def test_organizer_rechecks_exclusions_and_rejects_unverified_automatic_overrides(self):
        proposal = self.capture("A local backup")
        self.store.forget_span(proposal["revision_id"], 0, len(proposal["quote"]))
        self.assertEqual(policy.set_organizing(self.library, True), 0)
        self.assertFalse(self.library.items)
        ambiguous = self.capture("Need context", uncertainty="missing")
        with self.assertRaises(ValueError):
            self.library.accept(ambiguous["id"], automatic=True, operation="create")
        self.assertFalse(self.library.items)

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
