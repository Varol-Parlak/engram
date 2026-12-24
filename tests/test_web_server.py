"""Security and API integration tests for Engram's local web server."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from engram.web_desktop import _centered_window_bounds, _configure_profile_prefs
from engram.web_server import EngramWebServer, _native_dialog


class NativeDialogTests(unittest.TestCase):
    def test_pickers_preserve_unicode_and_release_their_owner_on_cancel(self):
        for kind, name, result in (("open_file", "askopenfilename", "çalışma.json"),
                                   ("save_file", "asksaveasfilename", "yedek.db"),
                                   ("choose_dir", "askdirectory", "")):
            with self.subTest(kind=kind), patch("tkinter.Tk") as root, \
                    patch("tkinter.filedialog." + name, return_value=result) as picker:
                self.assertEqual(_native_dialog(kind, title="Engram"), result)
                picker.assert_called_once_with(parent=root.return_value, title="Engram")
                root.return_value.destroy.assert_called_once_with()


class WebServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.server = EngramWebServer(Path(self.tmp.name), local_ai=False, background=False)
        self.server.start()
        self.addCleanup(self.server.stop)

    def _req(self, path, *, method="GET", body=None, token=None, origin=None):
        headers = {}
        if token is not None:
            headers["X-Engram-Token"] = token
        if origin is not None:
            headers["Origin"] = origin
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = Request(self.server.origin + path, data=data, headers=headers, method=method)
        return urlopen(req, timeout=10)

    def test_auth_and_origin_guards(self):
        with self.assertRaises(HTTPError) as ctx:
            self._req("/")
        self.assertEqual(ctx.exception.code, 403)

        with self.assertRaises(HTTPError) as ctx:
            self._req("/api/state")
        self.assertEqual(ctx.exception.code, 403)

        with self.assertRaises(HTTPError) as ctx:
            self._req("/api/state", token=self.server.token, origin="https://evil.example")
        self.assertEqual(ctx.exception.code, 403)

        with self.assertRaises(HTTPError) as ctx:
            self._req("/static/../web_server.py")
        self.assertEqual(ctx.exception.code, 404)

        with self._req(f"/?token={self.server.token}") as res:
            html = res.read().decode("utf-8")
            self.assertEqual(res.status, 200)
            self.assertIn(self.server.token, html)
            self.assertIn('translate="no"', html)
            self.assertIn('content="notranslate"', html)
            self.assertNotIn('class="dark"', html)

        self.server.service.set_theme(True)
        with self._req(f"/?token={self.server.token}") as res:
            html = res.read().decode("utf-8")
            self.assertIn('<html lang="en" translate="no" class="dark">', html)

        with self._req("/static/styles.css") as res:
            self.assertEqual(res.status, 200)
            self.assertIn("--bg:", res.read().decode("utf-8"))

    def test_profile_prefs_and_centered_bounds(self):
        profile = Path(self.tmp.name) / "profile"
        default = profile / "Default"
        default.mkdir(parents=True)
        (default / "Preferences").write_text(json.dumps({
            "keep": "yes",
            "translate": {"enabled": True},
            "browser": {"window_placement": {"left": 10}, "app_window_placement": {"x": 5}, "other": 1},
        }), encoding="utf-8")
        _configure_profile_prefs(profile)
        prefs = json.loads((default / "Preferences").read_text(encoding="utf-8"))
        self.assertEqual(prefs["keep"], "yes")
        self.assertFalse(prefs["translate"]["enabled"])
        self.assertNotIn("window_placement", prefs["browser"])
        self.assertNotIn("app_window_placement", prefs["browser"])
        self.assertEqual(prefs["browser"]["other"], 1)
        x, y, w, h = _centered_window_bounds(1260, 820)
        self.assertGreater(w, 0)
        self.assertGreater(h, 0)
        self.assertIsInstance(x, int)
        self.assertIsInstance(y, int)

    def test_end_to_end_workspace_api(self):
        tok = self.server.token

        def get(path):
            with self._req(path, token=tok) as res:
                return json.loads(res.read().decode("utf-8"))

        def post(path, body=None):
            with self._req(path, method="POST", body=body or {}, token=tok) as res:
                return json.loads(res.read().decode("utf-8"))

        # Theme persistence
        self.assertFalse(get("/api/state")["dark"])
        self.assertTrue(post("/api/theme")["dark"])
        self.assertTrue(get("/api/state")["dark"])

        # Seed project, item, capture, and review proposal
        proj = post("/api/projects/save", {"name": "Cedar", "description": "Minimalist test project"})
        pid = proj["id"]
        item = post("/api/items/save", {"title": "Ship web UI", "kind": "task", "state": "open", "project_id": pid})
        iid = item["id"]

        def capture():
            rid = self.server.service.store.capture(
                "chatgpt://conversation/t1/Plan#turn-1",
                "We decided to keep Engram calm and minimalist.",
                speaker="user",
                origin="chatgpt://conversation/t1/Plan#turn-1",
                written="2026-12-01T10:00:00+00:00",
                uncertain=False,
            )
            self.server.service.library.queue_local(
                rid,
                [dict(title="Keep UI minimalist", quote="keep Engram calm and minimalist.", kind="decision", state="decided", project_id=pid)],
            )
            return rid

        rid = self.server.service._run(capture)

        # Dashboard
        dash = get("/api/dashboard")
        self.assertEqual(dash["metrics"]["active_projects"], 1)
        self.assertEqual(dash["metrics"]["open_tasks"], 1)

        # Search (returns revision hit plus matching project card)
        search = get("/api/search?q=minimalist")
        self.assertTrue(any(r["id"] == rid for r in search["results"]))

        # Conversations & thread
        conv = get("/api/conversations?q=minimalist")
        self.assertEqual(len(conv["conversations"]), 1)
        thread = get(f"/api/thread/{rid}")
        self.assertEqual(len(thread["turns"]), 1)

        # Review accept + activity undo
        review = get("/api/review")
        self.assertEqual(len(review["proposals"]), 1)
        prop_id = review["proposals"][0]["id"]
        post("/api/review/accept", {"proposal_id": prop_id})
        self.assertEqual(len(get("/api/review")["proposals"]), 0)
        activity = get("/api/activity")
        self.assertTrue(activity["entries"])

        # Projects & timeline
        projects = get("/api/projects")
        self.assertTrue(any(p["id"] == pid for p in projects["projects"]))
        tl = get(f"/api/projects/{pid}/timeline")
        self.assertEqual(tl["name"], "Cedar")

        # Status & connections
        status = get("/api/status")
        self.assertEqual(status["capture_state"], "Ready")
        conn = post("/api/connections/scan")
        self.assertTrue(conn["scanned"])

        # Item still present
        self.assertTrue(any(i["id"] == iid for i in projects["all_items"]))


if __name__ == "__main__":
    unittest.main()
