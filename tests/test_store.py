import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engram.scanner import Scanner
from engram.store import Store, blocks, restore, sensitive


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

    def test_blocks_preserve_markdown_crlf_offsets_and_bound_long_lines(self):
        markdown = "## Pooling\r\n\r\nUse these defaults:\r\n\r\n- Size 15\r\n- Overflow 5"
        body = "  Intro.  \r\n\r\n " + markdown + "\r\n\r\n" + "word " * 200 + "Z" * 150
        chunks = list(blocks(body, max_chars=70))
        self.assertEqual(chunks[1], (body.index("##"), markdown))
        for offset, raw in chunks:
            self.assertLessEqual(len(raw), 70)
            self.assertEqual(body[offset:offset + len(raw)], raw)
        self.assertEqual("".join("".join(raw.split()) for _, raw in chunks), "".join(body.split()))

    def test_title_matches_are_ranked_with_body_and_sensitive_titles_are_omitted(self):
        body = "Uploaded the signed transcript on Tuesday."
        rid = self.store.capture("chatgpt://conversation/one/Erasmus%20Application%20Documents#turn-6", body)
        self.store.capture("chatgpt://conversation/two/Another%20Application#turn-3", "Still awaiting transcript.")
        self.store.capture("claude://conversation/c/password%3Dfernwood#turn-2", "Hello.")
        self.store.capture("messages://conversation/d/System%3A%20Orchard#turn-1", "Hi.")
        self.assertFalse(self.store.find("fernwood"))
        self.assertFalse(self.store.find("orchard"))
        hit, = self.store.find("Erasmus")
        self.assertEqual((hit["id"], hit["passage"]), (rid, body))
        self.assertEqual(self.store.find("Erasmus transcript")[0]["id"], rid)
        copied = self.store.capture("copy", "Erasmus")
        self.store.forget_span(copied, 0, len("Erasmus"))
        self.assertFalse(self.store.find("Erasmus", ids={rid}))
        self.assertTrue(self.store.find("transcript", ids={rid}))

    def test_fts_finds_inflected_stems_in_both_directions(self):
        for base, inflected in (("kod", "kodda"), ("rag", "ragda"), ("gpu", "gpuda"),
                                ("cache", "caching"), ("policy", "policies"), ("embed", "embeddings")):
            with self.subTest(base=base):
                a = self.store.capture(base, base)
                b = self.store.capture(inflected, inflected)
                self.assertIn(b, {r["id"] for r in self.store.find(base)})
                self.assertIn(a, {r["id"] for r in self.store.find(inflected)})

    def test_multi_term_and_rare_matches_surface_under_heavy_noise(self):
        self.store.capture("noise", "model project\n\n" * 2100)
        rare = self.store.capture("rare", "Orion.")
        self.assertEqual(self.store.find("model project Orion", limit=1)[0]["id"], rare)
        self.assertGreater(self.store.idf_weights("model Orion")["orion"], 2)
        combined = self.store.capture("chatgpt://conversation/a/Orion#turn-2", "The model\nfor this project.")
        hit, = self.store.find("model project Orion", limit=1)
        self.assertEqual(hit["id"], combined)
        self.assertEqual(hit["passage"], "The model\nfor this project.")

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

    def test_fts_reader_handles_turkish_concepts_filters_and_invalidation(self):
        from contextlib import closing
        from engram.library import Library
        from engram.purge import purge

        s = self.store
        tr_id = s.capture(
            "turkish.md",
            "Nimbos’a bir fikir ekledim.\nOyunlarımızda altyazı var.\nAltyazıları güncelledim.\nBir de • Türkçe",
            written="2025-05-01",
        )
        en_id = s.capture("repos.md", "Active repositories need regular backup.", written="2025-06-01")
        s.capture("noise.md", "\n".join(["backup backup backup"] * 650), written="2025-07-01")

        with closing(Store.reader(s.path)) as reader:
            self.assertIsNone(reader.index)
            self.assertEqual([r["id"] for r in reader.find("Nimbos")], [tr_id])
            self.assertEqual(len(reader.find("oyun")), 1)
            self.assertEqual(len(reader.find("altyazi")), 2)
            self.assertEqual([r["id"] for r in reader.find("kod deposu")], [en_id])
            self.assertIn(en_id, [r["id"] for r in reader.find("yedek", source="repos.")])
            self.assertEqual([r["id"] for r in reader.find("yedek", ids={en_id})], [en_id])
            self.assertEqual(
                [r["id"] for r in reader.find("yedek", since="2025-05-15", until="2025-06-15")],
                [en_id],
            )
            hit, = reader.find('"bir de • turkce"')
            self.assertEqual(hit["passage"], "Bir de • Türkçe")
            self.assertIsNone(reader.index)

        added = s.capture("fresh.md", "Yeni yedekleme stratejisi.", written="2025-08-01")
        with closing(Store.reader(s.path)) as reader:
            self.assertIn(added, [r["id"] for r in reader.find("backup", since="2025-07-15")])

        added_sid = next(r["source_id"] for r in s.revisions() if r["id"] == added)
        s.set("chat-history:" + added_sid, True)
        with closing(Store.reader(s.path)) as reader:
            self.assertNotIn(added, [r["id"] for r in reader.find("backup", since="2025-07-15")])

        s.set("chat-history:" + added_sid, False)
        purge(Library(s), added_sid, self.root / "Views")
        with closing(Store.reader(s.path)) as reader:
            self.assertNotIn(added, [r["id"] for r in reader.find("yedekleme")])
