from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from engram import monitor
from engram.library import Library
from engram.store import Store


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

    def test_separate_from_inbox_and_data(self):
        for home, roots in ((self.home, []), (self.home / "data", [self.folder])):
            with self.assertRaises(ValueError):
                monitor.validate(self.root, home, roots)
