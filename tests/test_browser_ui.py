from contextlib import closing
from pathlib import Path
import tempfile
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest

from engram.browser_ui import ALL_PROVIDERS, Browser, _catalog
from engram.store import Store


class BrowserDataTests(unittest.TestCase):
    def test_groups_by_provider_and_identity_using_latest_saved_turns(self):
        with closing(Store(":memory:")) as store:
            chat = "chatgpt://conversation/same"
            capture(store, f"{chat}/Old#turn-1", "Old prompt", path="prompt")
            reply = capture(store, f"{chat}/Plan%20%26%20ship#turn-10", "Reply", speaker="assistant")
            prompt = capture(store, f"{chat}/Plan%20%26%20ship#turn-1", "CafÉ prompt", path="prompt")
            capture(store, "claude://conversation/same/Plan#turn-1", "Independent thread")
            capture(store, "gemini://activity/one", "Prompt one")
            capture(store, "gemini://activity/two", "Prompt two")
            capture(store, "gemini://" + "a" * 64, "Legacy prompt")
            capture(store, f"{chat}/Bad#turn-no", "Malformed origin")
            capture(store, f"{chat}/Bad#turn-8", "Unsupported role", speaker="system")
            capture(store, "notes.txt", "Unrelated document")

            groups = _catalog(store)
            self.assertEqual(len(groups), 5)
            group = groups["chatgpt", "same"]
            self.assertEqual(group.title, "Plan & ship")
            self.assertEqual([(num, row["id"]) for num, row in group.turns], [(1, prompt), (10, reply)])
            self.assertTrue(group.matches(ALL_PROVIDERS, ("café", "reply")))
            self.assertFalse(group.matches("Claude", ("café",)))
            self.assertFalse(group.matches(ALL_PROVIDERS, ("old prompt",)))
            self.assertCountEqual([g.title for g in groups.values() if g.activity],
                                  ["Prompt one", "Prompt two", "Legacy prompt"])


class BrowserTkTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.root.attributes("-alpha", 0)
        self.root.geometry("940x510")
        self.addCleanup(self.root.destroy)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "browser.sqlite")
        self.addCleanup(self.store.close)
        self.calls = []
        self.app = SimpleNamespace(store=self.store,
                                   import_chat=lambda: self.calls.append("import"),
                                   evidence=lambda rid, quote: self.calls.append((rid, quote)))
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True)

    def _open_browser(self):
        browser = Browser(self.notebook, self.app)
        self.notebook.add(browser, text="Conversations")
        self.root.update()
        return browser

    def test_empty_browser_refreshes_after_external_import(self):
        browser = self._open_browser()
        self.assertEqual(browser.title.cget("text"), "No conversations yet")
        header = browser.winfo_children()[0]
        next(widget for widget in header.winfo_children() if isinstance(widget, ttk.Button)).invoke()
        self.assertEqual(self.calls, ["import"])

        with closing(Store(self.store.path)) as importing:
            capture(importing, "gemini://activity/fresh", "A fresh prompt")
        browser.refresh()
        self.assertIn("Standalone prompt", browser.details.cget("text"))
        self.assertIn("A fresh prompt", browser.transcript.get("1.0", "end"))

    def test_filters_transcript_and_opens_exact_selected_turn(self):
        prefix = "chatgpt://conversation/topic/Design"
        capture(self.store, f"{prefix}#turn-1", "First prompt")
        body = "Exact wording.\n\nNext line."
        reply = capture(self.store, f"{prefix}#turn-2", body, speaker="assistant")
        capture(self.store, "claude://conversation/another/Another#turn-1", "Another conversation")
        browser = self._open_browser()
        browser.query.set("NEXT line")
        browser._focus_results(None)
        self.assertEqual(browser.count.cget("text"), "1 result")
        self.assertIn("Assistant  ·  Turn 2", browser.transcript.get("1.0", "end"))
        browser.turn_picker.current(1)
        browser._open_source()
        self.assertEqual(self.calls, [(reply, body)])
        self.assertGreater(browser.transcript.winfo_width(), browser.table.winfo_width())
        self.assertGreater(browser.transcript.winfo_height(), 250)
        capture(self.store, "unrelated.txt", "An unrelated note")
        browser.refresh()
        self.assertEqual(browser.turn_picker.current(), 1)

        location = browser.transcript.tag_ranges("turn_1")[0]
        x, y, _, _ = browser.transcript.bbox(location)
        browser.turn_picker.current(0)
        browser._click_source(SimpleNamespace(x=x + 1, y=y + 1))
        self.assertEqual(self.calls, [(reply, body), (reply, body)])

        browser.provider.set("Claude")
        browser._apply_filters()
        self.assertEqual(browser.title.cget("text"), "No matching conversations")
        self.assertTrue(browser.open.instate(["disabled"]))


def capture(store, origin, body, *, path=None, speaker="user"):
    path = path or origin
    return store.capture(path, body, root=path, origin=origin, speaker=speaker,
                         written="2025-01-02T03:04:05+00:00", uncertain=False)


