from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram.recovery import daily_backup, restore_checked
from engram.store import Store


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root / "notes.db")
        self.addCleanup(self.store.close)
        self.backups = self.root / "backups"
        clock = patch("engram.recovery.datetime")
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def backup_on_day(self, days):
        self.clock.now.return_value = datetime(2025, 12, 1, tzinfo=timezone.utc) + timedelta(days=days)
        return daily_backup(self.store, self.backups)

    def test_daily_backups_skip_unchanged_days_and_keep_seven(self):
        first = self.backup_on_day(0)
        self.assertEqual(first, self.backup_on_day(1))
        self.store.capture("a.md", "First revision")
        changed = self.backup_on_day(1)
        self.assertNotEqual(first, changed)
        self.store.capture("a.md", "Second revision")
        self.assertEqual(changed, self.backup_on_day(1))
        with closing(Store(changed)) as snapshot:
            self.assertEqual(len(snapshot.revisions()), 1)
        self.assertNotEqual(changed, self.backup_on_day(2))

        unrelated = self.backups / "manual.db"
        unrelated.touch()
        for day in range(3, 11):
            self.store.set("counter", day)
            latest = self.backup_on_day(day)
        self.assertEqual(len(list(self.backups.glob("engram-*.db"))), 7)
        self.assertFalse(first.exists())
        self.assertTrue(unrelated.exists())
        with closing(Store(latest)) as snapshot:
            self.assertEqual(snapshot.get("counter"), 10)

    def test_corrupt_backup_is_replaced_only_when_copy_succeeds(self):
        latest = self.backup_on_day(0)
        latest.write_bytes(b"corrupt")
        with patch.object(self.store, "backup", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.backup_on_day(0)
        self.assertEqual(latest.read_bytes(), b"corrupt")
        self.assertEqual(latest, self.backup_on_day(0))
        with closing(Store(latest)) as snapshot:
            self.assertEqual(snapshot.revisions(), self.store.revisions())

    def test_restore_preserves_current_data_and_requires_reapproval(self):
        self.store.capture("a.md", "Backed up revision")
        permissions = {"roots": ["approved"], "project_root": "approved", "paused": False, "startup": True,
                       "views": ["custom"], "hints": True}
        for key, value in permissions.items():
            self.store.set(key, value)
        backup = self.backup_on_day(0)
        self.store.capture("a.md", "Current revision")
        self.store.find("current")
        restore_checked(self.store, backup)

        self.assertEqual(self.store.find("current"), [])
        self.assertEqual([row["body"] for row in self.store.revisions()], ["Backed up revision"])
        for key, value in {"roots": [], "project_root": "", "paused": True, "startup": False,
                           "views": None, "hints": False}.items():
            self.assertEqual(self.store.get(key, "missing"), value)
        before, = self.root.glob("notes.pre-restore-*.db")
        with closing(Store(before)) as snapshot:
            self.assertEqual(len(snapshot.revisions()), 2)
            self.assertEqual(snapshot.get("roots"), ["approved"])
        with closing(Store(backup)) as snapshot:
            self.assertEqual(snapshot.get("roots"), ["approved"])

    def test_invalid_restore_or_failed_install_leaves_live_store_usable(self):
        backup = self.backup_on_day(0)
        self.store.capture("a.md", "Current revision")
        corrupt = self.root / "corrupt.db"
        corrupt.write_bytes(b"corrupt")
        with self.assertRaises((sqlite3.DatabaseError, ValueError)):
            restore_checked(self.store, corrupt)
        self.assertEqual(len(self.store.revisions()), 1)
        self.assertFalse(list(self.root.glob("notes.pre-restore-*.db")))

        replace = os.replace

        def fail_live_install(source, destination):
            if destination == self.store.path:
                raise PermissionError("database in use")
            replace(source, destination)

        with patch("engram.recovery.os.replace", side_effect=fail_live_install):
            with self.assertRaises(PermissionError):
                restore_checked(self.store, backup)
        self.assertEqual(len(self.store.revisions()), 1)
        self.store.set("paused", False)
        self.assertFalse(self.store.get("paused"))

    def test_invalid_event_payload_rejected_before_swap(self):
        backup = self.backup_on_day(0)
        with closing(sqlite3.connect(backup)) as db, db:
            db.execute("INSERT INTO events(at,actor,action,data) VALUES('today','user','Accept','broken')")
        self.store.capture("intact.md", "Still present")
        with self.assertRaises(ValueError):
            restore_checked(self.store, backup)
        self.assertEqual(self.store.revisions()[0]["body"], "Still present")


if __name__ == "__main__":
    unittest.main()
