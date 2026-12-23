import unittest

from engram.store import Store
from engram.threads import get_thread, thread_label


class ThreadTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def capture(self, source, body, origin):
        return self.store.capture(source, body, root=source, origin=origin)

    def test_labels_decode_titles_and_leave_other_origins_as_written(self):
        self.assertEqual(thread_label("chatgpt://conversation/a%2Fb/Plan%20%2F%20notes%20%23%C3%A9#turn-12"),
                         "ChatGPT / Plan / notes #é / Turn 12")
        self.assertEqual(thread_label("claude://conversation/thread#turn-1"),
                         "Claude / Untitled conversation / Turn 1")
        for origin in ("gemini://activity/abc", "gemini://legacy", "C:/Notes/Plans.md",
                       "messages://conversation/malformed#turn-0", "chatgpt://conversation/thread#turn-x"):
            with self.subTest(origin=origin):
                self.assertEqual(thread_label(origin), origin)

    def test_thread_matches_provider_and_id_survives_title_changes_and_orders_numerically(self):
        prefix = "messages://conversation/a%2Fb"
        third = self.capture("turn10", "Later reply", f"{prefix}/Retitled#turn-10")
        second = self.capture("turn2", "Earlier reply", f"{prefix}/Original#turn-2")
        first = self.capture("turn1", "Prompt", f"{prefix}#turn-1")
        self.capture("other-thread", "Other thread", f"{prefix}-extra#turn-3")
        self.capture("other-provider", "Other provider", "claude://conversation/a%2Fb#turn-3")
        self.capture("invalid-origin", "Malformed origin", f"{prefix}/Retitled#turn-3abc")
        self.assertEqual([r["id"] for r in get_thread(self.store, second)], [first, second, third])

    def test_thread_keeps_selected_history_and_latest_siblings(self):
        prefix = "chatgpt://conversation/sample"
        selected = self.capture("selected", "Old prompt", f"{prefix}/Old#turn-1")
        self.capture("sibling", "Old reply", f"{prefix}/Old#turn-2")
        latest_selected = self.capture("selected", "New prompt", f"{prefix}/New#turn-1")
        latest_sibling = self.capture("sibling", "New reply", f"{prefix}/New#turn-2")
        self.assertEqual([r["id"] for r in get_thread(self.store, selected)],
                         [selected, latest_sibling])
        self.assertEqual([r["id"] for r in get_thread(self.store, latest_sibling)],
                         [latest_selected, latest_sibling])

    def test_standalone_and_missing_revisions_have_no_transcript(self):
        standalone = self.capture("activity", "Standalone prompt", "gemini://activity/example")
        self.assertEqual(get_thread(self.store, standalone), [])
        self.assertEqual(get_thread(self.store, "missing"), [])
