"""Desktop workflows exercised against a disposable modern library."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from engram import monitor
from engram.library import Library
from engram.store import Store
from engram.web_server import EngramService


class DesktopWorkflows(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "data"
        self.pages = self.home / "Views" / "Projects"
        self.app = self.open()
        self.addCleanup(lambda: self.app.close())

    def open(self):
        return EngramService(self.home, local_ai=False, background=False)

    def test_capture_restart_review_backup_restore(self):
        inbox = self.root / "inbox"
        inbox.mkdir()
        source = inbox / "note.md"
        text = "Nimbos’a sesli komut eklesem güzel olur.\nOyunlar için gerçek zamanlı altyazı."
        source.write_text(text, encoding="utf-8")
        self.assertEqual(self.app.get_state()["initial_tab"], "status")
        self.app.add_folder(str(inbox))
        self.app._tick_scan()
        self.app._tick_scan()
        self.assertEqual(self.app.get_status()["ai_waiting"], 1)
        self.app.set_theme(True)
        self.app.close()
        app = self.app = self.open()
        self.assertTrue(app.get_state()["dark"])
        self.assertEqual(app.get_state()["initial_tab"], "search")
        row, = app.search("altyazi")["results"]
        self.assertEqual(row["offset"], source.read_bytes().decode().index("Oyunlar"))
        pid = app.save_project("Nimbos", "A coding assistant")["id"]
        app._tick_scan()
        self.assertEqual(app.get_status()["ai_waiting"], 1)
        self.assertFalse(app.get_review()["proposals"])
        app._run(lambda: app.library.queue_local(row["id"], [
            dict(title=title, quote=quote, kind="idea", state="suggested", project_id=None)
            for quote, title in zip(text.splitlines(), ("Voice commands", "Game subtitles"))
        ]))
        proposals = app.get_review()["proposals"]
        self.assertEqual({p["title"] for p in proposals}, {"Voice commands", "Game subtitles"})
        app.review_accept(proposals[0]["id"])
        app.rebuild_views()
        snapshot = str(self.root / "before-rename.sqlite3")
        app.backup(snapshot)
        app.save_project("Renamed", project_id=pid)
        with self.assertRaises(FileExistsError):
            app.backup(snapshot)
        with patch.object(app, "busy_scan", True), self.assertRaises(ValueError):
            app.restore(snapshot)
        self.assertEqual(app.get_dashboard()["projects"][0]["name"], "Renamed")
        app.restore(snapshot)
        self.assertEqual(app.get_status()["roots"], [])
        self.assertTrue(app.get_status()["paused"])
        self.assertEqual(app.get_status()["ai_waiting"], 1)
        self.assertEqual(len(app.get_review()["proposals"]), 1)
        self.assertEqual(len(app.get_projects()["all_items"]), 1)
        self.assertTrue(next(self.pages.glob("*.md")).read_text(encoding="utf-8").startswith("# Nimbos"))
        self.assertEqual(source.read_text(encoding="utf-8"), text)

    def test_foreign_restore_waits_for_privacy_review(self):
        app = self.app
        snapshot = self.root / "foreign.db"
        body = "A malachite sample preserves the foreign restore test evidence."
        with closing(Store(snapshot)) as store:
            library = Library(store)
            pid = library.project("Foreign test project")
            rid = store.capture("sample.md", body)
            library.manual("Foreign sample", "note", "mentioned", pid, revision_id=rid, quote=body)
        app.restore(str(snapshot))
        self.assertFalse(app.get_state()["ai_available"])
        self.assertTrue(app.get_status()["privacy_pause"])
        self.assertTrue(any(row["id"] == rid for row in app.search("malachite")["results"]))
        self.assertFalse(app._run(lambda: app.store.ai_body(rid)))
        self.assertFalse(list(self.pages.glob("*.md")))
        self.assertGreaterEqual(app.get_status()["ai_waiting"], 1)
        app.toggle_ai()
        self.assertTrue(app.get_state()["ai_available"])
        self.assertEqual(app._run(lambda: app.store.ai_body(rid)), body)
        self.assertTrue(any("Foreign sample" in p.read_text(encoding="utf-8") for p in self.pages.glob("*.md")))

    def test_history_controls_across_large_preview(self):
        app = self.app

        def seed():
            revisions = [app.store.capture(f"old-series-{n}.md", f"Historical example number {n}.",
                                           written="2024-06-01") for n in range(64)]
            with app.store.db:
                app.store.db.executemany("DELETE FROM ai_jobs WHERE revision_id=?", ((r,) for r in revisions))

        app._run(seed)
        stale = app.preview_history(source="old-series-1")
        preview = app.preview_history(source="old-series-")
        self.assertEqual(preview["selected_count"], 64)
        with self.assertRaises(ValueError):
            app.start_history(stale["preview_id"])
        app.start_history(preview["preview_id"])
        self.assertEqual(app.get_status()["rescan"]["total"], 64)
        for state in ("paused", "active"):
            app.toggle_history()
            self.assertEqual(app.get_status()["rescan"]["state"], state)
        app.cancel_history()
        self.assertEqual(app._run(lambda: app.queue.rescan_status()[1]["cancelled"]), 64)

    def test_edited_markdown_needs_confirmation_for_specific_saved_copy(self):
        app = self.app
        pid = app.save_project("Example")["id"]
        page = next(self.pages.glob("*.md"))
        page.write_text("Personal edit", encoding="utf-8")
        app.save_project("Example", "Updated", project_id=pid)
        copy, = app.get_state()["view_conflicts"]
        self.assertEqual(Path(copy).read_text(encoding="utf-8"), "Personal edit")
        self.assertEqual(page.read_text(encoding="utf-8"), "Personal edit")
        page.write_text("A newer edit", encoding="utf-8")
        self.assertFalse(app.rebuild_views(confirm=True)["ok"])
        self.assertEqual(page.read_text(encoding="utf-8"), "A newer edit")
        self.assertTrue(app.rebuild_views(confirm=True)["ok"])
        self.assertIn("Updated", page.read_text(encoding="utf-8"))
        self.assertFalse(app.get_state()["view_conflicts"])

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
        # A Windows clock tick can cover both writes. Make the new source
        # unambiguously newer than the exclusion without a timing-dependent sleep.
        with patch("engram.store.datetime") as clock:
            clock.now.return_value = datetime(2099, 1, 1, tzinfo=timezone.utc)
            fresh = app._run(lambda: app.store.capture("new.md", quote + " I wrote this again."))
        app.remember_span(fresh, 0, len(quote), quote)
        self.assertIn(quote, app._run(lambda: app.store.ai_body(fresh)))
        self.assertNotIn(quote, app._run(lambda: app.store.ai_body(rid)))

    def test_tracking_obeys_pause_stop_and_changes_during_discovery(self):
        app = self.app
        parent = self.root / "work"
        folder = parent / "Test"
        folder.mkdir(parents=True)
        (folder / "README.md").write_text("A description of a new project.", encoding="utf-8")
        self.assertEqual(app.choose_watch_folder(str(parent), preview=True)["path"], str(parent))
        self.assertFalse(app.get_status()["project_root"])
        app._run(lambda: app.store.set("project_root", str(parent)))
        app.toggle_pause()
        app._tick_watch(manual=True)
        self.assertFalse(app.get_dashboard()["projects"])
        app.toggle_pause()
        app._tick_watch(manual=True)
        project, = app.get_dashboard()["projects"]
        self.assertEqual(app.get_state()["revisions_count"], 1)
        self.assertEqual(app.get_timeline(project["id"])["name"], "Test")
        (parent / "Another").mkdir()
        scan = monitor.discover(str(parent), [])

        def stop_while_reading(*_):
            app.stop_watch()
            return scan

        with patch("engram.monitor.discover", side_effect=stop_while_reading):
            app._tick_watch(manual=True)
        self.assertEqual(len(app.get_dashboard()["projects"]), 1)
        app._run(lambda: app.store.set("project_root", str(parent)))
        app._tick_watch(manual=True)
        self.assertEqual(len(app.get_dashboard()["projects"]), 2)

    def test_connections_combine_and_discard_stale_results(self):
        app = self.app
        for source in ("one", "two"):
            app._run(lambda: app.store.capture(source, "Idea: add offline map bookmarks", root=source))

        def stale(*_):
            app.save_project("New project")
            return [{"id": "outdated"}]

        with patch("engram.memory.analyze", side_effect=stale):
            self.assertFalse(app.scan_connections()["findings"])
        finding = app.scan_connections()["findings"][0]
        app.combine_connection(finding["id"])
        item, = app._run(lambda: list(app.library.items.values()))
        self.assertEqual(len(item["evidence"]), 2)

    def test_automatic_capture_invalidates_findings_and_refreshes_search(self):
        app = self.app
        inbox = self.root / "inbox"
        inbox.mkdir()
        note = inbox / "note.md"
        renamed = inbox / "renamed.md"
        body = "Idea: add offline map bookmarks"
        app._run(lambda: app.store.capture("other", body, root="other"))
        app.add_folder(str(inbox))

        def capture(change):
            before = app.get_state()["revision"]
            change()
            app._tick_scan()
            app._tick_scan()
            self.assertGreater(app.get_state()["revision"], before)
            self.assertFalse(app.get_connections()["scanned"])
            self.assertFalse(app.get_connections()["findings"])

        capture(lambda: note.write_text(body, encoding="utf-8"))
        finding, = app.scan_connections()["findings"]
        before = app.get_state()["revision"]
        app._tick_scan()
        self.assertEqual(app.get_state()["revision"], before)
        self.assertEqual(app.get_connections()["findings"], [finding])
        capture(lambda: note.rename(renamed))
        row, = app.search("bookmarks", source="renamed.md")["results"]
        self.assertFalse(row["deleted"])
        self.assertEqual(row["origin"], str(note))
        self.assertEqual(row["path"], str(renamed))
        with self.assertRaises(ValueError):
            app.combine_connection(finding["id"])

        app.scan_connections()
        capture(lambda: renamed.write_text("An updated atlas entry.", encoding="utf-8"))
        self.assertEqual(len(app.search("atlas")["results"]), 1)
        app.scan_connections()
        capture(renamed.unlink)
        self.assertTrue(app.search("atlas")["results"][0]["deleted"])
        app.scan_connections()
        capture(lambda: renamed.write_text("An updated atlas entry.", encoding="utf-8"))
        restored, = app.search("atlas")["results"]
        self.assertFalse(restored["deleted"])
        self.assertEqual(app.get_state()["revisions_count"], 3)

    def test_purge_invalidates_evidence_even_after_cleanup_failure(self):
        app = self.app
        for source in ("one", "two"):
            app._run(lambda: app.store.capture(source, "Idea: add offline map bookmarks", root=source))
        self.assertTrue(app.scan_connections()["findings"])
        row, = app.search("bookmarks", source="one")["results"]
        app.preview_history()
        before = app.get_state()["privacy_revision"]
        with patch("engram.purge.discard", side_effect=OSError("sidecar busy")), self.assertRaises(OSError):
            app.purge_source(row["source_id"])
        self.assertGreater(app.get_state()["privacy_revision"], before)
        self.assertFalse(app.get_connections()["findings"])
        self.assertIsNone(app._history_preview)
        self.assertFalse(app.search("bookmarks", source="one")["results"])
        self.assertEqual(len(app.search("bookmarks")["results"]), 1)

    def test_exclusion_stays_effective_when_vector_cleanup_fails(self):
        app = self.app
        body = "A secluded campsite near the lake."
        rid = app._run(lambda: app.store.capture("one", body))
        app.scan_connections()
        before = app.get_state()["privacy_revision"]
        with patch("engram.intelligence.prune_excluded", side_effect=OSError("busy")), self.assertRaises(OSError):
            app.exclude_span(rid, 0, len(body), body)
        self.assertGreater(app.get_state()["privacy_revision"], before)
        self.assertFalse(app.get_connections()["scanned"])
        self.assertFalse(app._run(lambda: app.store.ai_body(rid)).strip())
        self.assertEqual(app.search("campsite")["results"][0]["body"], body)

    def test_dashboard_recent_safe_active_projects_only(self):
        app = self.app
        with patch("engram.library.now", return_value="2025-01-01T08:00:00Z"):
            demo = app.save_project("Demo", "Build the next report. " * 15)["id"]
            other = app.save_project("Other", "password=hidden-description")["id"]
            archived = app.save_project("Archive", status="archived")["id"]
            app.save_item("Send the sample report", "task", "open", demo)
            app.save_item("token=hidden-title", "idea", "postponed", demo)
            app.save_item("Finished", "task", "done", demo)
            app.save_item("Excluded", "task", "open", archived)
        app._run(lambda: app.store.capture(f"git://{demo}/1234567", "1234567 Add a report example",
                                           written="2025-02-02T08:00:00Z", speaker="reference", root=f"project:{demo}"))
        app._run(lambda: app.store.capture(f"git://{other}/7654321", "7654321 secret=hidden-ref",
                                           written="2025-03-02T08:00:00Z", speaker="reference", root=f"project:{other}"))
        data = app.get_dashboard()
        self.assertEqual(data["metrics"], dict(active_projects=2, open_tasks=1, unfinished_ideas=0))
        self.assertEqual([p["id"] for p in data["projects"]], [demo, other])
        self.assertEqual(data["projects"][0]["last_activity"], "2025-02-02")
        self.assertNotIn("hidden-", str(data))
