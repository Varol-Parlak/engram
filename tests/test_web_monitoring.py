"""Capture approvals and project monitoring in an isolated desktop service."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener

from engram.web_server import EngramWebServer


class MonitoringTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.server = EngramWebServer(self.root / "library", local_ai=False, background=False)
        self.addCleanup(self.server.stop)
        self.app = self.server.service
        self.projects = self.root / "projects"
        (self.projects / "Cedar").mkdir(parents=True)
        (self.projects / "Cedar" / "README.md").write_text("Cedar test project.", encoding="utf-8")

    def test_folder_and_index_previews_do_not_start_capture(self):
        self.server.start()
        client = build_opener(ProxyHandler({}))

        def post(route, **payload):
            req = Request(self.server.origin + "/api/status/" + route, data=json.dumps(payload).encode(),
                          headers={"X-Engram-Token": self.server.token, "Origin": self.server.origin,
                                   "Content-Type": "application/json"})
            with client.open(req, timeout=5) as response:
                return json.load(response)

        inbox = self.root / "inbox"
        inbox.mkdir()
        with patch("engram.web_server._native_dialog", side_effect=[str(inbox), str(self.projects), ""]):
            folder = post("folders/add", preview=True)
            index = post("index_projects", preview=True)
            self.assertTrue(post("folders/add", preview=True)["cancelled"])
        self.assertEqual(folder["path"], str(inbox))
        self.assertEqual(index["path"], str(self.projects))
        self.assertFalse(self.app.get_status()["roots"])
        self.assertFalse(self.app.get_dashboard()["projects"])
        self.assertEqual(self.app.get_state()["revisions_count"], 0)
        post("folders/add", path=folder["path"])
        self.assertEqual(self.app.get_status()["roots"][0]["path"], str(inbox))
        self.assertEqual(post("index_projects", path=index["path"])["result"]["documents"], 1)
        self.assertFalse(self.app.get_status()["project_root"])

    def test_invalid_exclusions_preserve_previous_rules(self):
        self.app.save_exclusions("  drafts\\** \n\ndrafts/**\n*.tmp")
        for invalid in ("C:\\docs", "C:docs", "../drafts", "docs/../*", "/docs", "."):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "relative glob"):
                self.app.save_exclusions("new/**\n" + invalid)
        self.assertEqual(self.app.get_status()["exclusions"], "drafts/**\n*.tmp")

    def test_manual_rescan_checks_projects_on_battery_and_respects_pause(self):
        app = self.app
        app._run(lambda: app.store.set("project_root", str(self.projects)))
        with patch("engram.windows.on_battery", return_value=True), patch.object(
            app._work_pool, "submit", side_effect=lambda task, **kw: task(**kw)
        ):
            app._tick_watch()
            self.assertFalse(app.get_dashboard()["projects"])
            app.toggle_pause()
            app.trigger_rescan()
            self.assertFalse(app.get_dashboard()["projects"])
            app.toggle_pause()
            app.trigger_rescan()
            self.assertEqual(app.get_state()["revisions_count"], 1)

    def test_new_exclusions_stop_inflight_discovery_before_the_next_project(self):
        app = self.app
        (self.projects / "Oak").mkdir()
        app._run(lambda: app.store.set("project_root", str(self.projects)))

        def change_rules(*args, **kwargs):
            app.save_exclusions("Oak/**")

        with patch("engram.catalog.readme", side_effect=change_rules) as readme:
            app._tick_watch(manual=True)
            readme.assert_called_once()
        self.assertFalse(app.get_dashboard()["projects"])
        app._tick_watch(manual=True)
        self.assertEqual([p["name"] for p in app.get_dashboard()["projects"]], ["Cedar"])
