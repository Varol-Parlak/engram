from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engram.scanner import InboxFile, Scan, Scanner
from engram.store import Store


class CaptureSafetyTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = Store(self.root / "capture.db")
        self.addCleanup(self.store.close)

    def reconcile(self, *files, pending=(), complete=True):
        items = [InboxFile(path, body, "2026-12-23", identity) for path, body, identity in files]
        present = {file.path for file in items} | set(pending)
        return self.store.reconcile(self.root, Scan(items, present, complete, [], len(pending)))

    def test_conflict_matches_edit_in_same_scan_then_both_paths_diverge(self):
        self.reconcile(("notes.md", "initial", "original"))
        self.assertEqual(len(self.reconcile(
            ("conflict.md", "merged text", "copy"), ("notes.md", "merged text", "original"))), 1)
        self.assertEqual(len(self.reconcile(
            ("conflict.md", "conflict edit", "copy"), ("notes.md", "original edit", "original"))), 2)
        self.assertEqual({(row["path"], row["body"]) for row in self.store.revisions()}, {
            ("notes.md", "initial"), ("notes.md", "merged text"),
            ("notes.md", "original edit"), ("conflict.md", "conflict edit"),
        })

    def test_identical_copy_keeps_its_baseline_across_restart(self):
        self.reconcile(("a.md", "shared text", "original"), ("b.md", "shared text", "copy"))
        copy = Store(self.store.path)
        self.addCleanup(copy.close)
        self.store = copy
        self.assertEqual(len(self.reconcile(
            ("a.md", "new original", "original"), ("b.md", "shared text", "copy"))), 1)
        self.assertEqual(len(self.reconcile(
            ("a.md", "new original", "original"), ("b.md", "new original", "copy"))), 1)
        self.assertEqual({row["path"] for row in self.store.revisions() if row["body"] == "new original"},
                         {"a.md", "b.md"})

    def test_offline_file_does_not_block_deletion_or_interrupt_rename_history(self):
        deleted, moved, offline = self.reconcile(
            ("gone.md", "deleted", "gone"), ("old.md", "old body", "moved"),
            ("offline.md", "offline body", "offline"))
        self.reconcile(pending=("new.md", "offline.md"))
        rows = {row["id"]: row for row in self.store.revisions()}
        self.assertTrue(rows[deleted]["deleted"])
        self.assertFalse(rows[offline]["deleted"])
        edited, = self.reconcile(("new.md", "changed while renaming", "moved"), pending=("offline.md",))
        rows = {row["id"]: row for row in self.store.revisions()}
        self.assertEqual(rows[moved]["source_id"], rows[edited]["source_id"])
        self.assertEqual(rows[moved]["path"], "new.md")
        self.assertFalse(rows[moved]["deleted"])
        self.assertTrue(rows[deleted]["deleted"])

    def test_partial_file_is_only_captured_after_its_final_name_is_stable(self):
        scanner = Scanner()
        path = self.root / "capture.part.md"
        path.write_text("partial", encoding="utf-8")
        for _ in range(2):
            self.assertFalse(self.store.reconcile(self.root, scanner.scan(self.root, [])))
        path.write_text("complete note", encoding="utf-8")
        final = path.rename(self.root / "capture.md")
        self.assertFalse(self.store.reconcile(self.root, scanner.scan(self.root, [])))
        self.assertEqual(len(self.store.reconcile(self.root, scanner.scan(self.root, []))), 1)
        row, = self.store.revisions()
        self.assertEqual((row["path"], row["body"]), (str(final), "complete note"))

    def test_reused_identity_after_deletion_does_not_move_old_history(self):
        old, = self.reconcile(("a.md", "deleted note", "reused"))
        self.reconcile()
        self.reconcile(pending=("b.md",))
        new, = self.reconcile(("b.md", "unrelated note", "reused"))
        rows = {row["id"]: row for row in self.store.revisions()}
        self.assertNotEqual(rows[old]["source_id"], rows[new]["source_id"])
        self.assertTrue(rows[old]["deleted"])
        self.assertEqual(rows[old]["path"], "a.md")
