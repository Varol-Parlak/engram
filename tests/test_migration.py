from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram.store import SCHEMA_VERSION, V2_SCHEMA, Store, digest, restore, validate


class MigrationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def create_v1_database(self, path):
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE sources(id TEXT PRIMARY KEY, root TEXT NOT NULL,
                    path TEXT NOT NULL UNIQUE, identity TEXT, deleted INTEGER DEFAULT 0);
                CREATE TABLE revisions(id TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
                    origin TEXT NOT NULL, speaker TEXT NOT NULL, written TEXT NOT NULL,
                    uncertain INTEGER NOT NULL, captured TEXT NOT NULL, body TEXT NOT NULL,
                    digest TEXT NOT NULL, warning INTEGER NOT NULL);
                CREATE INDEX by_source ON revisions(source_id);
                CREATE INDEX by_digest ON revisions(digest);
                CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
                    actor TEXT NOT NULL, action TEXT NOT NULL, data TEXT NOT NULL);
                CREATE TABLE ignored(root TEXT NOT NULL, token TEXT PRIMARY KEY);
                PRAGMA user_version=1;
                INSERT INTO settings VALUES ('paused', 'true');
                INSERT INTO sources VALUES ('source-id', 'inbox', 'a.md', 'identity', 0);
                INSERT INTO events VALUES (4, '2025-12-01', 'user', 'edit', '{}');
                INSERT INTO events VALUES (8, '2025-12-02', 'user', 'edit', '{}');
                DELETE FROM events WHERE seq=8;
                """)
            for rowid, revision_id, body in ((5, "first", "Version one"), (9, "second", "Version two")):
                db.execute("INSERT INTO revisions VALUES (?, ?, 'a.md', 'user', '2025-12-01', 0,"
                           "'2025-12-02', ?, ?, 0)", (revision_id, "source-id", body, digest(body)))
                db.execute("UPDATE revisions SET rowid=? WHERE id=?", (rowid, revision_id))
            db.execute("INSERT INTO ignored VALUES ('inbox', ?)", (digest("ignored.md"),))

    def assert_v1_records_preserved(self, store):
        self.assertEqual(store.db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        self.assertTrue(store.get("paused"))
        self.assertEqual([row["id"] for row in store.revisions()], ["second", "first"])
        self.assertEqual([row[0] for row in store.db.execute("SELECT rowid FROM revisions ORDER BY rowid")],
                         [5, 9])
        self.assertEqual(store.find("Version one")[0]["source_id"], "source-id")
        self.assertIsNone(store.capture("ignored.md", "Ignored note", root="inbox"))
        self.assertEqual([tuple(row) for row in store.db.execute("SELECT * FROM events")],
                         [(4, "2025-12-01", "user", "edit", "{}")])
        self.assertEqual(store.db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()[0], 8)
        for table in ("automation", "automation_reviews"):
            self.assertEqual(store.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_v1_live_database_migrates_and_remains_usable(self):
        path = self.root / "live.db"
        self.create_v1_database(path)
        with closing(Store(path)) as store:
            self.assert_v1_records_preserved(store)
            snapshot, = self.root.glob("live.pre-v3-*.db")
            with closing(sqlite3.connect(snapshot)) as original:
                self.assertEqual(validate(original), 1)
                self.assertEqual(original.execute("SELECT COUNT(*) FROM revisions").fetchone()[0], 2)
            with store.db:
                store.db.execute("INSERT INTO automation VALUES ('review', 1)")
                store.db.execute("INSERT INTO automation_reviews VALUES (4, 'review', 1)")
        with closing(Store(path)) as reopened:
            self.assertEqual(tuple(reopened.db.execute("SELECT * FROM automation").fetchone()), ("review", 1))
            with reopened.db:
                reopened.db.execute("DELETE FROM events WHERE seq=4")
            self.assertIsNone(reopened.db.execute("SELECT seq FROM automation_reviews").fetchone())

    def test_v1_backup_restore_upgrades_only_the_restored_copy(self):
        backup, dest = self.root / "v1.db", self.root / "restored.db"
        self.create_v1_database(backup)
        before = backup.read_bytes()
        restore(backup, dest)
        self.assertEqual(backup.read_bytes(), before)
        with closing(Store(dest)) as store:
            self.assert_v1_records_preserved(store)

    def test_v2_restore_preserves_reviews_and_disables_automation(self):
        backup, dest = (self.root / name for name in ("backup.db", "restored.db"))
        self.create_v1_database(backup)
        with closing(sqlite3.connect(backup)) as db, db:
            db.executescript(V2_SCHEMA + "PRAGMA user_version=2;")
            seq = db.execute("INSERT INTO events VALUES (NULL, '2025-12-01', 'user', 'edit', '{}')").lastrowid
            db.execute("INSERT INTO automation VALUES ('review', 1)")
            db.execute("INSERT INTO automation VALUES ('tag', 0)")
            db.execute("INSERT INTO automation_reviews VALUES (?, 'review', 1)", (seq,))
        restore(backup, dest)
        with closing(Store(dest)) as restored:
            self.assertEqual([tuple(row) for row in restored.db.execute("SELECT * FROM automation ORDER BY action")],
                             [("review", 0), ("tag", 0)])
            self.assertEqual(tuple(restored.db.execute("SELECT * FROM automation_reviews").fetchone()),
                             (seq, "review", 1))
            self.assertFalse(restored.ai_available())
        with closing(sqlite3.connect(backup)) as snapshot:
            self.assertEqual(validate(snapshot), 2)
            self.assertEqual(snapshot.execute("SELECT enabled FROM automation WHERE action='review'").fetchone()[0], 1)

    def test_migration_rolls_back_if_schema_creation_fails(self):
        path = self.root / "live.db"
        self.create_v1_database(path)
        with patch("engram.store.V2_SCHEMA", "CREATE TABLE automation(action TEXT); invalid SQL;"):
            with self.assertRaises(sqlite3.DatabaseError):
                Store(path)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='automation'").fetchone())
        with closing(Store(path)) as store:
            self.assert_v1_records_preserved(store)

    def test_invalid_and_future_databases_leave_destination_intact(self):
        live = self.root / "live.db"
        with closing(Store(live)) as store:
            store.set("marker", "preserved")
        before = live.read_bytes()
        for name, sql in (("future", f"PRAGMA user_version={SCHEMA_VERSION + 1}"),
                          ("incomplete_v1", "PRAGMA user_version=1"),
                          ("incomplete_v2", "PRAGMA user_version=2")):
            with self.subTest(name=name):
                candidate = self.root / (name + ".db")
                with closing(sqlite3.connect(candidate)) as db:
                    db.execute(sql)
                original = candidate.read_bytes()
                with self.assertRaises(ValueError):
                    Store(candidate)
                self.assertEqual(candidate.read_bytes(), original)
                with self.assertRaises(ValueError):
                    restore(candidate, live)
                self.assertEqual(live.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
