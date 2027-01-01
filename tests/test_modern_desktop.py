"""Desktop workflows exercised against a disposable modern library."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from engram.store import Store
from engram.web_server import EngramService


class DesktopWorkflows(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "data"
        self.app = self.open()
        self.addCleanup(lambda: self.app.close())

    def open(self):
        return EngramService(self.home, local_ai=False, background=False)

    def test_capture_restart_search_backup_restore(self):
        inbox = self.root / "inbox"
        inbox.mkdir()
        source = inbox / "note.md"
        text = "Nimbos’a sesli komut eklesem güzel olur.\nOyunlar için gerçek zamanlı altyazı."
        source.write_text(text, encoding="utf-8")
        self.assertEqual(self.app.get_state()["initial_tab"], "status")
        self.app.add_folder(str(inbox))
        self.app._tick_scan()
        self.app._tick_scan()
        self.app.set_theme(True)
        self.app.close()
        app = self.app = self.open()
        self.assertTrue(app.get_state()["dark"])
        self.assertEqual(app.get_state()["initial_tab"], "ask")
        row, = app.search("altyazi")["results"]
        self.assertEqual(row["offset"], source.read_bytes().decode().index("Oyunlar"))
        snapshot = str(self.root / "before-edit.sqlite3")
        app.backup(snapshot)
        with self.assertRaises(FileExistsError):
            app.backup(snapshot)
        with patch.object(app, "busy_scan", True), self.assertRaises(ValueError):
            app.restore(snapshot)
        app._run(lambda: app.store.capture("extra.md", "Extra line after backup"))
        self.assertEqual(app.get_state()["revisions_count"], 2)
        app.restore(snapshot)
        self.assertEqual(app.get_status()["roots"], [])
        self.assertTrue(app.get_status()["paused"])
        self.assertEqual(app.get_state()["revisions_count"], 1)
        self.assertEqual(source.read_text(encoding="utf-8"), text)

    def test_foreign_restore_waits_for_privacy_review(self):
        app = self.app
        snapshot = self.root / "foreign.db"
        body = "A malachite sample preserves the foreign restore test evidence."
        with closing(Store(snapshot)) as store:
            rid = store.capture("sample.md", body)
        app.restore(str(snapshot))
        self.assertFalse(app.get_state()["ai_available"])
        self.assertTrue(app.get_status()["privacy_pause"])
        self.assertTrue(any(row["id"] == rid for row in app.search("malachite")["results"]))
        self.assertFalse(app._run(lambda: app.store.ai_body(rid)))
        app.toggle_ai()
        self.assertTrue(app.get_state()["ai_available"])
        self.assertEqual(app._run(lambda: app.store.ai_body(rid)), body)

    def test_unicode_selections_and_out_of_date_results(self):
        app = self.app
        body = "📚 One. An idea to forget. Keep the rest."
        quote = "An idea to forget."
        rid = app._run(lambda: app.store.capture("notes.md", body))
        start = body.index(quote)
        end = start + len(quote)
        with self.assertRaises(ValueError):
            app.exclude_span(rid, start + 1, end + 1, quote)
        before = app.get_state()
        app.exclude_span(rid, start, end, quote)
        self.assertGreater(app.get_state()["privacy_revision"], before["privacy_revision"])
        self.assertNotIn(quote, app._run(lambda: app.store.ai_body(rid)))
        self.assertIn(quote, app.get_evidence(rid)["body"])
        with self.assertRaises(ValueError):
            app.remember_span(rid, start, end, quote)
        with patch("engram.store.datetime") as clock:
            clock.now.return_value = datetime(2099, 1, 1, tzinfo=timezone.utc)
            fresh = app._run(lambda: app.store.capture("new.md", quote + " I wrote this again."))
        app.remember_span(fresh, 0, len(quote), quote)
        self.assertIn(quote, app._run(lambda: app.store.ai_body(fresh)))
        self.assertNotIn(quote, app._run(lambda: app.store.ai_body(rid)))

    def test_automatic_capture_tracks_rename_edit_delete_and_restore(self):
        app = self.app
        inbox = self.root / "inbox"
        inbox.mkdir()
        note = inbox / "note.md"
        renamed = inbox / "renamed.md"
        body = "Idea: add offline map bookmarks"
        app.add_folder(str(inbox))

        def capture(change):
            before = app.get_state()["revision"]
            change()
            app._tick_scan()
            app._tick_scan()
            self.assertGreater(app.get_state()["revision"], before)

        capture(lambda: note.write_text(body, encoding="utf-8"))
        before = app.get_state()["revision"]
        app._tick_scan()
        self.assertEqual(app.get_state()["revision"], before)
        capture(lambda: note.rename(renamed))
        row, = app.search("bookmarks", source="renamed.md")["results"]
        self.assertFalse(row["deleted"])
        self.assertEqual(row["origin"], str(note))
        self.assertEqual(row["path"], str(renamed))
        capture(lambda: renamed.write_text("An updated atlas entry.", encoding="utf-8"))
        self.assertEqual(len(app.search("atlas")["results"]), 1)
        capture(renamed.unlink)
        self.assertTrue(app.search("atlas")["results"][0]["deleted"])
        capture(lambda: renamed.write_text("An updated atlas entry.", encoding="utf-8"))
        restored, = app.search("atlas")["results"]
        self.assertFalse(restored["deleted"])
        self.assertEqual(app.get_state()["revisions_count"], 2)

    def test_purge_invalidates_evidence_even_after_cleanup_failure(self):
        app = self.app
        for source in ("one", "two"):
            app._run(lambda: app.store.capture(source, "Idea: add offline map bookmarks", root=source))
        row, = app.search("bookmarks", source="one")["results"]
        before = app.get_state()["privacy_revision"]
        with patch("engram.purge.discard", side_effect=OSError("sidecar busy")), self.assertRaises(OSError):
            app.purge_source(row["source_id"])
        self.assertGreater(app.get_state()["privacy_revision"], before)
        self.assertFalse(app.search("bookmarks", source="one")["results"])
        self.assertEqual(len(app.search("bookmarks")["results"]), 1)

    def test_exclusion_stays_effective_when_vector_cleanup_fails(self):
        app = self.app
        body = "A secluded campsite near the lake."
        rid = app._run(lambda: app.store.capture("one", body))
        before = app.get_state()["privacy_revision"]
        with patch("engram.intelligence.prune_excluded", side_effect=OSError("busy")), self.assertRaises(OSError):
            app.exclude_span(rid, 0, len(body), body)
        self.assertGreater(app.get_state()["privacy_revision"], before)
        self.assertFalse(app._run(lambda: app.store.ai_body(rid)).strip())
        self.assertEqual(app.search("campsite")["results"][0]["body"], body)
