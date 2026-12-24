from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engram.store import Store
from engram.library import Library
from engram.purge import purge
from engram.views import generate


class PurgeTests(unittest.TestCase):
    def propose(self, library, rid, title, quote):
        library.queue_local(rid, [dict(title=title, kind="idea", state="suggested", project_id=None, quote=quote)])

    def test_removing_one_source_preserves_independent_correction(self):
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "test.db")
            try:
                lib = Library(store)
                blue = store.capture("blue", "Captured blue subject")
                red = store.capture("red", "Captured red subject")
                key = lib.manual("Corrected title", "idea", "suggested", None,
                                 revision_id=blue, quote="Captured blue subject")
                lib.manual("Corrected title", "idea", "suggested", None, item_id=key,
                           revision_id=red, quote="Captured red subject")
                sid = next(r["source_id"] for r in store.revisions() if r["id"] == red)
                purge(lib, sid, Path(tmp) / "views")
                self.assertEqual(lib.items[key]["title"], "Corrected title")
                self.assertEqual(len(lib.items[key]["evidence"]), 1)
            finally:
                store.close()

    def test_removing_completion_evidence_reconstructs_prior_open_state(self):
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "test.db")
            try:
                library = Library(store)
                first = store.capture("work.md", "Add SQLite rollback tests.")
                second = store.capture("verification.md", "SQLite rollback tests are complete.")
                item = library.manual("SQLite rollback tests", "task", "open", None,
                                      revision_id=first, quote="Add SQLite rollback tests.")
                library.queue_local(second, [dict(title="SQLite rollback tests", kind="task", state="done",
                                                 project_id=None, quote="SQLite rollback tests are complete.")])
                library.accept(next(iter(library.proposals)))
                self.assertEqual(library.items[item]["state"], "done")
                source = next(r["source_id"] for r in store.revisions() if r["id"] == second)
                purge(library, source, Path(tmp) / "Views")
                self.assertEqual(library.items[item]["state"], "open")
            finally:
                store.close()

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
                first_revision = store.capture(source, body)
                sid = store.revisions()[0]["source_id"]
                self.propose(lib, first_revision, "cobalt-private-signal", "Idea: cobalt-private-signal")
                first = lib.accept(next(iter(lib.proposals)), project_id=project)
                second_revision = store.capture(source, "Idea: second-private-signal")
                other = store.capture("unrelated.md", "Idea: public")
                self.propose(lib, second_revision, "second-private-signal", "Idea: second-private-signal")
                self.propose(lib, other, "public", "Idea: public")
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
