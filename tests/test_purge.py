from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engram.store import Store
from engram.purge import purge


class PurgeTests(unittest.TestCase):
    def test_purge_scrubs_history_and_keeps_other_evidence(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / "original.md"
            body = "Idea: cobalt-private-signal\nNote: pending-private-signal"
            source.write_text(body, encoding="utf-8")
            store = Store(base / "test.db")
            try:
                store.capture(source, body)
                sid = store.revisions()[0]["source_id"]
                store.capture(source, "Idea: second-private-signal")
                store.capture("unrelated.md", "Idea: public")
                self.assertTrue(store.find("cobalt"))
                purge(store, sid)
                self.assertEqual(source.read_text(encoding="utf-8"), body)
                self.assertIsNone(store.capture(source, body))
                self.assertFalse(store.find("cobalt"))
                self.assertEqual(len(store.revisions()), 1)
                self.assertNotIn("private-signal", "\n".join(store.db.iterdump()))
                self.assertNotIn(b"private-signal", store.path.read_bytes())
            finally:
                store.close()
