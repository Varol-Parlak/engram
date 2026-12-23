from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram.library import Library
from engram.store import Store
from engram.timeline import overview


class TimelineTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "timeline.sqlite")
        self.addCleanup(self.store.close)
        self.library = Library(self.store)
        with patch("engram.library.now", return_value="2025-01-01T08:00:00Z"):
            self.pid = self.library.project("Demo")
            self.other = self.library.project("Unrelated")

    def reference(self, origin, body, written, *, pid=None, speaker="reference"):
        return self.store.capture(origin, body, written=written, speaker=speaker,
                                  root="project:" + (pid or self.pid))

    def test_saved_sources_summary_and_recent_first_order(self):
        readme = self.reference(r"Z:\Demo\README.md", "# Demo\n\nPrepare local reports.",
                                "2025-02-01T11:00:00Z")
        early = self.reference(f"git://{self.pid}/aaaaaaa", "aaaaaaa Improve imports",
                               "2025-02-03T11:00:00+03:00")
        late = self.reference(f"git://{self.pid}/bbbbbbb", "bbbbbbb Add export",
                              "2025-02-03T09:00:00Z")
        self.reference(r"Z:\Other\README.md", "Other project details", "2025-02-04", pid=self.other)
        self.reference(r"Z:\Demo\chat.txt", "Unreviewed chat", "2025-02-04", speaker="user")
        self.reference(r"Z:\Demo\private.txt", "Unrelated reference", "2025-02-04")

        changes = self.store.db.total_changes
        result = overview(self.library, self.pid, today=date(2025, 2, 15))
        self.assertEqual(self.store.db.total_changes, changes)
        self.assertEqual([entry["revision_id"] for entry in result["entries"]],
                         [late, early, readme, None])
        self.assertIn("Prepare local reports.", result["summary"])
        self.assertIn("bbbbbbb Add export", result["summary"])
        self.assertEqual(result["entries"][2]["quote"], "Prepare local reports.")
        self.assertEqual(result["stale"], [])

    def test_inactivity_uses_evidence_and_substantive_edit_dates(self):
        with patch("engram.library.now", return_value="2025-01-16T00:00:00Z"):
            idea = self.library.manual("Schedule exports", "idea", "suggested", self.pid)
            changed = self.library.manual("Review imports", "task", "open", self.pid)
            self.library.manual("Write finished manual", "task", "done", self.pid)
            self.library.manual("Routine note", "note", "mentioned", self.pid)
        with patch("engram.library.now", return_value="2025-01-17T00:00:00Z"):
            self.library.manual("Write new manual", "task", "open", self.pid)

        quote = "TODO: Review report format"
        revision = self.store.capture("notes.md", quote, written="2025-01-10T00:00:00Z")
        with patch("engram.library.now", return_value="2025-02-14T00:00:00Z"):
            task = self.library.manual("Review report format", "task", "open", self.pid,
                                       revision_id=revision, quote=quote)
            self.library.manual("Review imports and exports", "task", "open", self.pid, item_id=changed)
        result = overview(self.library, self.pid, today=date(2025, 2, 15))
        self.assertEqual([entry["item_id"] for entry in result["stale"]], [idea, task])
        self.assertEqual(result["stale"][1]["written"], "2025-01-10T00:00:00Z")
        self.assertEqual(result["stale"][1]["revision_id"], revision)
        self.assertEqual(result["stale"][1]["quote"], quote)

        self.library.undo(self.library.events[-1]["seq"])
        result = overview(self.library, self.pid, today=date(2025, 2, 15))
        self.assertEqual({entry["item_id"] for entry in result["stale"]}, {idea, task, changed})
        self.assertFalse(any(entry["text"] == "Review imports and exports" for entry in result["entries"]))

    def test_sensitive_previews_and_evidence_are_omitted(self):
        self.reference(f"git://{self.pid}/aaaaaaa", "aaaaaaa password=example-secret", "2025-02-03")
        self.reference(r"Z:\Demo\README.md", "Harmless description\npassword=do-not-show", "2025-02-02")
        quote = "Potential direction"
        revision = self.store.capture("private-note.md", f"{quote}\ntoken=do-not-show", written="2025-01-01")
        self.library.manual(quote, "idea", "suggested", self.pid, revision_id=revision, quote=quote)
        self.library.manual("API key=secret-value", "task", "open", self.pid)
        result = overview(self.library, self.pid, today=date(2025, 2, 15))
        self.assertEqual([entry["label"] for entry in result["entries"]], ["New project"])
        self.assertNotIn("Harmless description", result["summary"])
        self.assertEqual(result["stale"], [])
