from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram import intelligence
from engram.conversations import import_conversations
from engram.library import Library
from engram.purge import purge
from engram.recovery import restore_checked
from engram.store import Store
from engram.threads import branch_context


class EvidencePrivacyTests(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.store = Store(self.home / "engram.sqlite")
        self.addCleanup(self.store.close)

    def test_forget_filters_overlaps_and_copies_with_manual_search_intact(self):
        protected = "I prefer roasted chicory"
        decision = "Use SQLite for Engram."
        body = f"{protected}. {decision}"
        rid = self.store.capture("a.md", body)
        epoch = self.store.ai_epoch()
        self.assertTrue(self.store.forget_span(rid, 0, len(protected)))
        self.assertNotEqual(epoch, self.store.ai_epoch())
        self.assertFalse(self.store.forget_span(rid, 0, len(protected)))
        self.assertFalse(self.store.ai_span(rid, 1, len(body)))
        self.assertTrue(self.store.ai_span(rid, body.index(decision), len(body)))
        self.assertIn(protected, self.store.find("chicory")[0]["passage"])
        copy = self.store.capture("copy.md", "Earlier I PREFER roasted\nchicory. Choose blue.")
        fresh = self.store.capture("fresh.md", "Chicory is an option for the coffee substitute.")
        with closing(Store.reader(self.store.path)) as reader:
            self.assertFalse(reader.ai_text("A copied phrase: I PREFER roasted chicory."))
            self.assertNotIn("chicory", reader.ai_body(copy))
            self.assertIn(decision, reader.ai_body(rid))
            self.assertTrue(reader.ai_span(fresh))

    def test_reindex_skips_credentials_and_rejects_late_vectors(self):
        private = "I prefer roasted chicory"
        rid = self.store.capture("mixed.md", f"{private}. Use SQLite.")
        unchanged = self.store.capture("other.md", "Independent note.")
        self.store.capture("credential.md", '"password": "synthetic-example"')
        path = intelligence.vector_path(self.store)
        args = self.store.path, path, {}
        sent = []

        def embed(texts):
            sent.extend(texts)
            self.store.forget_span(rid, 0, len(private))
            return [[1, 0] for _ in texts]

        with patch("engram.local_model.embed", embed):
            with self.assertRaisesRegex(ValueError, "Privacy settings changed"):
                intelligence.index_batch(*args, reconcile=True)
        self.assertFalse(any("synthetic-example" in text for text in sent))
        sent.clear()

        def collect(texts):
            sent.extend(texts)
            return [[1, 0] for _ in texts]

        with patch("engram.local_model.embed", collect):
            self.assertEqual(intelligence.index_batch(*args, reconcile=True)["indexed"], 2)
            self.assertIn("Independent note.", sent)
            self.assertTrue(any("Use SQLite." in text for text in sent))
            self.assertFalse(any("chicory" in text for text in sent))
            self.store.forget_span(rid, 0, len(private + ". Use SQLite."))
            sent.clear()
            self.assertEqual(intelligence.index_batch(*args, reconcile=True)["indexed"], 1)
            self.assertFalse(sent)
        self.assertTrue(self.store.ai_span(unchanged))

    def test_restore_reapplies_local_forgetting_and_permanent_erasure(self):
        rid = self.store.capture("old.md", "Private phrase. Use SQLite.")
        erased = self.store.capture("erase.md", "Erased source text.")
        backup = self.home / "before.db"
        self.store.backup(backup)
        self.store.forget_span(rid, 0, len("Private phrase"))
        sid = next(row["source_id"] for row in self.store.revisions() if row["id"] == erased)
        purge(Library(self.store), sid, self.home / "Views")
        epoch = self.store.ai_epoch()
        restore_checked(self.store, backup)
        self.assertNotEqual(epoch, self.store.ai_epoch())
        self.assertTrue(self.store.ai_available())
        self.assertNotIn("Private phrase", self.store.ai_body(rid))
        self.assertTrue(self.store.find("Private phrase"))
        self.assertFalse(self.store.find("Erased source text"))
        self.assertIsNone(self.store.capture("erase.md", "Erased source text."))

    def test_foreign_restore_stays_paused_until_acknowledged(self):
        backup = self.home / "foreign-backup.db"
        with closing(Store(self.home / "foreign.db")) as foreign:
            rid = foreign.capture("foreign.md", "Released note.")
            foreign.backup(backup)
        restore_checked(self.store, backup)
        self.assertFalse(self.store.ai_available())
        self.assertEqual(self.store.ai_body(rid), "")
        self.assertTrue(self.store.find("Released"))
        self.store.resume_ai()
        self.assertEqual(self.store.ai_body(rid), "Released note.")

    def test_remember_again_applies_only_to_new_evidence(self):
        phrase = "I prefer roasted chicory"
        original = self.store.capture("old.md", phrase)
        self.store.forget_span(original, 0, len(phrase))
        duplicate = self.store.capture("copy.md", phrase)
        self.assertFalse(self.store.can_remember(original))
        self.assertFalse(self.store.can_remember(duplicate))
        # Windows can assign the same timestamp to several consecutive writes.
        # Reauthorization requires strictly newer evidence.
        with patch("engram.store.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.now(timezone.utc) + timedelta(minutes=1)
            fresh = self.store.capture("new.md", phrase + " with breakfast.")
        self.assertTrue(self.store.can_remember(fresh))
        self.store.remember_span(fresh, 0, len(phrase))
        self.assertTrue(self.store.ai_span(fresh, 0, len(phrase)))
        self.assertFalse(self.store.ai_text(phrase))
        self.assertTrue(self.store.ai_text(phrase, evidence=[
            dict(revision_id=fresh, start=0, end=len(phrase), quote=phrase),
        ]))
        self.assertFalse(self.store.ai_span(original))
        self.assertFalse(self.store.ai_span(duplicate))
        self.store.forget_span(fresh, 0, len(phrase))
        self.assertFalse(self.store.ai_span(fresh, 0, len(phrase)))

    def test_import_keeps_explicit_ancestry_and_does_not_use_sibling(self):
        def turn(ident, parent, role, body):
            return dict(parent=parent, message={"id": ident, "author": {"role": role},
                                                "content": {"parts": [body]}})

        path = self.home / "conversations.json"
        mapping = {
            "q": turn("q", None, "user", "Which database?"),
            "a": turn("a", "q", "assistant", "SQLite."),
            "b": turn("b", "q", "assistant", "Postgres."),
            "r": turn("r", "a", "user", "That one."),
        }
        path.write_text(json.dumps([dict(id="thread", current_node="r", mapping=mapping)]), encoding="utf-8")
        self.assertEqual(import_conversations(self.store, path)["added"], 4)
        self.assertEqual(import_conversations(self.store, path)["duplicates"], 4)
        selected = self.store.find('"That one."')[0]["id"]
        context = branch_context(self.store, selected)
        self.assertEqual([row["body"] for row in context], ["Which database?", "SQLite."])
        self.assertEqual(self.store.db.execute("SELECT message_id FROM conversation_heads").fetchone()[0], "r")
        parent = context[-1]
        self.store.forget_span(parent["id"], 0, len(parent["body"]))
        self.assertEqual(branch_context(self.store, selected), [])
