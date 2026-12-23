import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engram.scanner import Scanner
from engram.store import Store, restore, sensitive


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "notes.db")
        self.addCleanup(self.store.close)

    def test_original_and_old_versions_survive_restarts(self):
        s = self.store
        first = s.capture("a.md", "First line\nİkinci altyazı", written="2025-05-01")
        self.assertIsNone(s.capture("a.md", "First line\nİkinci altyazı"))
        s.capture("a.md", "Second", written="2025-05-03")
        s.capture("a.md", "First line\nİkinci altyazı", written="2025-05-04")
        self.assertEqual(len(s.revisions()), 3)
        with_db = Store(s.path)
        self.addCleanup(with_db.close)
        hit, = with_db.find("altyazi", source="a.", until="2025-05-02")
        self.assertEqual(hit["id"], first)
        self.assertEqual(hit["offset"], 11)
        self.assertEqual(with_db.find("altyazi", source="unrelated"), [])
        with_db.rebuild()
        self.assertEqual(len(with_db.find("altyazi", since="2025-05-03")), 1)

    def test_conflicts_rename_delete_and_missed_changes(self):
        s, scan = self.store, Scanner()
        inbox = self.root / "inbox"
        inbox.mkdir()

        def poll():
            return s.reconcile(inbox, scan.scan(inbox, []))

        a = inbox / "a.md"
        a.write_text("start", encoding="utf-8")
        self.assertFalse(poll())
        a.write_text("complete", encoding="utf-8")
        self.assertFalse(poll())
        self.assertEqual(len(poll()), 1)
        a.rename(inbox / "moved.md")
        poll()
        poll()
        b = inbox / "moved (conflict).md"
        b.write_text("complete", encoding="utf-8")
        poll()
        self.assertFalse(poll())
        self.assertEqual(len(s.revisions()), 1)
        self.assertTrue(s.revisions()[0]["path"].endswith("moved.md"))
        b.write_text("altered", encoding="utf-8")
        poll()
        poll()
        b.unlink()
        poll()
        self.assertEqual(len(s.revisions()), 2)
        self.assertEqual(sum(r["deleted"] for r in s.revisions()), 1)
        self.assertEqual((inbox / "moved.md").read_text(), "complete")

    def test_atomic_backup_and_bad_restore(self):
        s = self.store
        s.set("paused", True)
        s.capture("a", "password: invented")
        self.assertTrue(sensitive(s.revisions()[0]["body"]))
        backup = self.root / "backup.db"
        target = self.root / "restore.db"
        s.backup(backup)
        restore(backup, target)
        backup.write_bytes(b"bad backup")
        with self.assertRaises((sqlite3.DatabaseError, ValueError)):
            restore(backup, target)
        copy = Store(target)
        self.addCleanup(copy.close)
        self.assertTrue(copy.get("paused"))
        self.assertEqual(copy.revisions(), s.revisions())

    def test_future_database_rejected(self):
        path = self.root / "future.db"
        db = sqlite3.connect(path)
        db.execute("PRAGMA user_version=999")
        db.close()
        with self.assertRaises(ValueError):
            Store(path)

    def test_literal_phrase_can_include_stop_words_and_punctuation(self):
        self.store.capture("a", "Bir de • Türkçe\nBir Türkçe de")
        hit, = self.store.find('"bir de • turkce"')
        self.assertEqual(hit["passage"], "Bir de • Türkçe")

    def test_changing_approved_parent_keeps_deletion_tracking(self):
        nested = self.root / "nested"
        nested.mkdir()
        path = nested / "sample.md"
        path.write_text("Saved", encoding="utf-8")
        for directory in (nested, self.root):
            scanner = Scanner()
            for _ in range(2):
                self.store.reconcile(directory, scanner.scan(directory, []))
        path.unlink()
        self.store.reconcile(self.root, scanner.scan(self.root, []))
        row, = self.store.revisions()
        self.assertEqual(row["root"], str(self.root))
        self.assertEqual(row["deleted"], 1)
