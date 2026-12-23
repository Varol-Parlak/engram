from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engram.store import Store
from engram.library import Library
from engram.purge import purge
from engram.views import generate


class PurgeTests(unittest.TestCase):
    def test_purge_scrubs_history_and_keeps_other_evidence(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            folder = base / "Views"
            source = base / "original.md"
            body = "Idea: cobalt-private-signal\nNote: pending-private-signal"
            source.write_text(body, encoding="utf-8")
            store = Store(base / "test.db")
            try:
                lib = Library(store)
                project = lib.project("Test")
                store.capture(source, body)
                sid = store.revisions()[0]["source_id"]
                lib.process()
                first = lib.accept(next(iter(lib.proposals)), project_id=project)
                store.capture(source, "Idea: second-private-signal")
                other = store.capture("unrelated.md", "Idea: public")
                lib.process()
                second = lib.accept(next(k for k, p in lib.proposals.items() if p["revision_id"] == other))
                lib.merge(first, second)
                generate(folder, lib.projects, lib.items)
                self.assertTrue(store.find("cobalt"))
                purge(lib, sid, folder)
                self.assertEqual(source.read_text(encoding="utf-8"), body)
                self.assertIsNone(store.capture(source, body))
                self.assertFalse(store.find("cobalt"))
                self.assertEqual(len(store.revisions()), 1)
                self.assertFalse(lib.proposals)
                self.assertEqual(lib.items[first]["evidence"][0]["revision_id"], other)
                self.assertNotIn("private-signal", "\n".join(store.db.iterdump()))
                for path in folder.rglob("*.md"):
                    self.assertNotIn("private-signal", path.read_text(encoding="utf-8"))
                self.assertNotIn(b"private-signal", store.path.read_bytes())
            finally:
                store.close()
