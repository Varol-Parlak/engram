from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from engram import monitor, observations
from engram.library import Library
from engram.store import Store
from engram.work_queue import WorkQueue


class MonitorTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "projects"
        self.folder = self.root / "Demo"
        self.folder.mkdir(parents=True)
        self.doc = self.folder / "README.md"
        self.doc.write_text("First version")
        store = Store(self.home / "data" / "engram.sqlite")
        self.addCleanup(store.close)
        self.lib = Library(store)
        self.git = patch("engram.monitor.git_history.recent_commits", return_value=[
            dict(sha="ab"*20, written="2025-01-01T00:00:00+00:00", subject="Add sample")])
        self.git.start()
        self.addCleanup(self.git.stop)

    def scan(self, *exclusions):
        scan = monitor.discover(str(self.root), list(exclusions))
        list(monitor.apply_updates(self.lib, scan))
        return scan

    def test_repeated_scan_and_rename_and_reversion(self):
        scan = self.scan()
        self.assertEqual((scan.created, scan.documents, scan.commits), (1, 1, 1))
        pid, = self.lib.projects
        self.lib.project("New name", "My summary", project_id=pid)
        self.doc.write_text("Second version")
        self.assertEqual(self.scan().documents, 1)
        self.doc.write_text("First version")
        self.assertEqual(self.scan().documents, 1)
        self.assertEqual(self.scan().documents, 0)
        self.assertEqual(len(self.lib.projects), 1)
        self.assertEqual(self.lib.projects[pid]["description"], "My summary")
        rows = self.lib.store.revisions()
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(r["speaker"] == "reference" for r in rows))

    def test_exclusions_and_undo(self):
        self.assertEqual(self.scan("Demo/**").created, 0)
        result = self.scan("**/README.*", "**/.git/**")
        self.assertEqual((result.created, result.documents, result.commits), (1, 0, 0))
        self.lib.undo(self.lib.events[-1]["seq"])
        self.assertEqual(self.scan().created, 0)
        self.assertFalse(self.lib.store.revisions())
        (self.root / "More").mkdir()
        self.assertEqual(self.scan().created, 1)

    def test_reference_assessments_only_queue_the_new_head_on_bound_open_work(self):
        pid = self.lib.project("Demo")
        self.lib.manual("Complete the demo workflow", "task", "open", pid)
        self.scan()
        queue = WorkQueue(self.lib.store)
        self.assertIsNone(queue.claim())
        commits = [dict(sha=key * 20, written=f"2025-01-{day:02}T00:00:00+00:00", subject=subject)
                   for key, day, subject in (("ef", 3, "Document the workflow"), ("cd", 2, "Add runner"),
                                             ("ab", 1, "Add sample"))]
        self.doc.write_text("Updated README")
        with patch("engram.monitor.git_history.recent_commits", return_value=commits):
            scan = self.scan()
            self.assertEqual((scan.documents, scan.commits), (1, 2))
            self.assertEqual(queue.totals()["pending"], 1)
            claim = queue.claim()
            row = self.lib.store.db.execute("SELECT origin FROM revisions WHERE id=?", (claim.revision_id,)).fetchone()
            self.assertEqual(row[0], f"git://{pid}/{'ef' * 20}")
            self.assertTrue(observations.current_reference(self.lib.store, claim.revision_id))
            self.assertFalse(self.scan().commits)
        branch = [dict(sha="aa" * 20, written="2025-01-04T00:00:00+00:00", subject="Another branch")]
        with patch("engram.monitor.git_history.recent_commits", return_value=branch):
            self.scan()
        self.assertIsNone(queue.claim())
        self.assertFalse(observations.current_reference(self.lib.store, claim.revision_id))

    def test_bound_readme_changes_queue_once_when_head_is_unchanged(self):
        self.scan()
        pid, = self.lib.projects
        self.lib.manual("Complete the demo workflow", "task", "open", pid)
        self.doc.write_text("Document the workflow")
        self.scan()
        queue = WorkQueue(self.lib.store)
        claim = queue.claim()
        self.assertTrue(observations.current_reference(self.lib.store, claim.revision_id))
        self.assertIsNone(queue.claim())
        self.doc.write_text("Replace the workflow documentation")
        self.scan()
        self.assertFalse(observations.current_reference(self.lib.store, claim.revision_id))
        self.assertEqual(queue.totals()["pending"], 1)

    def test_separate_from_inbox_and_data(self):
        for home, roots in ((self.home, []), (self.home / "data", [self.folder])):
            with self.assertRaises(ValueError):
                monitor.validate(self.root, home, roots)
