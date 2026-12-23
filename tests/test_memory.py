from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engram import memory
from engram.library import Library
from engram.store import Store


class MemoryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "library.db"
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.lib = Library(self.store)

    def repeated(self):
        note = "Idea: add offline map bookmarks"
        self.store.capture("chatgpt://one", note, root="one", written="2025-01-01")
        self.store.capture("claude://two", note, root="two", written="2025-02-01")
        return next(r for r in memory.analyze(self.path) if r["kind"] == "repeat")

    def test_compare_does_not_write_and_combination_is_reversible(self):
        repeat = self.repeated()
        self.assertFalse(self.lib.items)
        self.assertFalse(self.lib.events)
        self.lib.process()
        key = memory.combine(self.lib, repeat)
        self.assertEqual(self.lib.items[key]["state"], "suggested")
        self.assertEqual(len(self.lib.items[key]["evidence"]), 2)
        self.assertFalse(self.lib.proposals)
        self.lib.undo(self.lib.history()[0]["seq"])
        self.assertEqual(len(self.lib.proposals), 2)
        self.assertFalse(self.lib.items)

    def test_dismissed_pair_stays_hidden(self):
        repeat = self.repeated()
        memory.hide(self.lib, repeat)
        self.assertFalse(memory.analyze(self.path))

    def test_exclude_assistant_reference_and_sensitive_passages(self):
        for i, role in enumerate(["assistant", "reference", "user"]):
            self.store.capture(str(i), "Idea: embedded speech processing", root=str(i), speaker=role)
        self.store.capture("private", "password: secret\nIdea: embedded speech processing")
        self.assertEqual(len(memory.facts(self.lib)), 1)
        self.assertFalse(memory.analyze(self.path))

    def test_conflict_never_merged(self):
        pair = self.repeated()
        with self.assertRaises(ValueError):
            memory.combine(self.lib, dict(pair, kind="conflict"))
        self.assertFalse(self.lib.items)
