"""Exercise the desktop service's embedding and contextual queues without requiring Ollama."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from engram import local_model
from engram.store import Store
from engram.web_server import EngramService

PROMPT = "Maybe add a command palette to Cedar."


class WebJobsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "app"
        self.idle = self.enterContext(patch("engram.windows.idle", return_value=False))
        self.battery = self.enterContext(patch("engram.windows.on_battery", return_value=False))
        self.load = self.enterContext(patch("engram.windows.heavy_load", return_value=False))
        self.embed = self.enterContext(patch.object(local_model, "embed", side_effect=lambda texts, **kw: [[1., 0.]] * len(texts)))
        self.chat = self.enterContext(patch.object(local_model, "chat", return_value={"description": "An eligible description."}))
        self.enterContext(patch.object(local_model, "installed_models", return_value=["cedar:8b"]))
        self.enterContext(patch.object(local_model, "model_status", return_value=("80% GPU · CPU fallback", True)))
        self.app = self.enterContext(closing(EngramService(self.home, background=False)))

    def capture(self, app=None):
        app = app or self.app
        return app._run(lambda: app.store.capture("decision.md", PROMPT))

    def drain(self):
        for _ in range(25):
            if not self.app.jobs.step():
                return
        self.fail("Local AI did not drain its queue")

    def test_context_backfill_yields_to_readers_new_capture_and_privacy(self):
        app = self.app

        def add(number):
            def save():
                rid = app.store.capture(f"messages://conversation/idle#turn-{number}", f"Turn {number}.")
                app.jobs.invalidate(capture=True)
                return rid
            return app._run(save)

        add(1)
        second = add(2)
        self.drain()
        self.assertFalse(app.get_status()["context_progress"]["total"])
        self.idle.return_value = True
        self.load.return_value = True
        self.assertFalse(app.jobs.step())
        self.load.return_value = False
        with app._ai_reader():
            self.assertFalse(app.jobs.step())
        app.jobs.next_context = 0
        self.assertTrue(app.jobs.step())
        self.assertEqual(app.get_status()["context_progress"]["complete"], 1)
        add(3)
        app.jobs.next_context = 0
        self.assertTrue(app.jobs.step())  # New original embeddings first.
        self.assertEqual(self.chat.call_count, 1)
        entered, release = Event(), Event()

        def delayed(*args, **kw):
            entered.set()
            release.wait(5)
            return {"description": "Stale."}

        self.chat.side_effect = delayed
        with ThreadPoolExecutor() as pool:
            future = pool.submit(app.jobs.step)
            self.assertTrue(entered.wait(5))
            app.exclude_span(second, 0, len("Turn 2."))
            release.set()
            self.assertTrue(future.result(timeout=5))
        self.assertIsNotNone(app.get_status()["context_progress"])

    def test_large_archive_can_pause_during_reconciliation_and_resume_across_pages(self):
        app = self.app
        with closing(Store(app.db_path)) as importer:
            for n in range(513):
                importer.capture("log.md", f"An archived reference numbered {n}.", speaker="reference")

        read = Store.ai_body
        reads = []

        def pause(reader, revision_id):
            reads.append(revision_id)
            if len(reads) == 1:
                app.toggle_ai()
            return read(reader, revision_id)

        with patch.object(Store, "ai_body", pause):
            app.jobs.step()
        self.assertEqual(len(reads), 1)
        self.assertTrue(app.get_status()["background_ai_paused"])
        self.embed.assert_not_called()
        app.toggle_ai()
        app.jobs.step()
        self.assertIn("64/513 passages indexed", app.get_state()["ai_status"])
        self.assertEqual([len(call.args[0]) for call in self.embed.call_args_list], [16] * 4)

    def test_live_indexing_progress_persists_across_batches(self):
        app = self.app
        app._run(lambda: app.store.capture("big.md", "Progress chunk sentence. " * 4000))
        mid_states = []

        def fake_embed(texts, **kw):
            mid_states.append(app.get_state())
            return [[1., 0.]] * len(texts)

        self.embed.side_effect = fake_embed
        self.assertTrue(app.jobs.step())
        self.assertGreaterEqual(len(mid_states), 2)
        first = mid_states[0]
        self.assertEqual(first["index_stats"]["indexed"], 0)
        self.assertGreater(first["index_stats"]["total"], 64)
        self.assertEqual(first["index_stats"]["pending"], first["index_stats"]["total"])
        self.assertIn("%", first["ai_status"])
        self.assertIn("left", first["ai_status"])
        later = mid_states[-1]
        self.assertGreater(later["index_stats"]["indexed"], 0)
        self.assertGreater(later["index_stats"]["pending"], 0)
        self.assertIn(f"{later['index_stats']['indexed']}/{later['index_stats']['total']} passages indexed",
                      later["ai_status"])
        app._run(app.jobs._pick)
        picked = app.get_state()
        self.assertNotIn("Indexing locally…", picked["ai_status"])
        self.assertIn("left", picked["ai_status"])
        self.assertIn("64/", picked["ai_status"])
        app._run(lambda: setattr(app.jobs, "active", None))
        app.jobs.pending = True
        self.assertTrue(app.jobs.step())
        done = app.get_state()
        self.assertEqual(done["index_progress"], 100)
        self.assertEqual(done["index_stats"]["pending"], 0)
        total = done["index_stats"]["total"]
        self.assertIn(f"{total}/{total} passages indexed", done["ai_status"])
        self.assertNotIn("left", done["ai_status"])

    def test_embeddings_accept_moderate_battery_and_memory_load(self):
        app = self.app
        self.capture()
        self.battery.side_effect = lambda *, below=101: 35 < below
        self.load.side_effect = lambda *, memory_limit=90: 92 >= memory_limit
        self.drain()
        self.assertTrue(self.embed.called)
        self.assertEqual(app.get_state()["index_progress"], 100)
        self.embed.reset_mock()
        app._run(lambda: app.store.capture("another.md", "Another note."))
        app.jobs.invalidate(capture=True)
        self.battery.side_effect = lambda *, below=101: 19 < below
        self.assertFalse(app.jobs.step())

    def test_embedding_outage_and_retry(self):
        app = self.app
        self.capture()
        self.embed.side_effect = local_model.ModelUnavailable("offline")
        self.assertTrue(app.jobs.step())
        self.assertIn("Unavailable", app.get_state()["ai_status"])
        self.embed.side_effect = lambda texts, **kw: [[1., 0.]] * len(texts)
        app.reindex()
        self.drain()
        self.assertIn("1/1 passages indexed", app.get_state()["ai_status"])
        self.assertEqual(app.get_state()["index_progress"], 100)

    def test_history_only_excludes_exchange_and_restores(self):
        app = self.app

        def seed():
            app.store.capture("g0", "How do I make pasta?", speaker="user",
                              origin="gemini://conversation/pasta#activity",
                              written="2020-01-01T00:00:00Z", uncertain=False)
            app.store.capture("g1", "Boil semolina noodles.", speaker="assistant",
                              origin="gemini://conversation/pasta#activity",
                              written="2020-01-01T00:00:00Z", uncertain=False)
            app.store.capture("g2", "We picked SQLite.", speaker="user",
                              origin="gemini://conversation/sample#activity",
                              written="2020-01-02T00:00:00Z", uncertain=False)

        app._run(seed)
        app.toggle_filter_one_offs()
        self.drain()
        self.assertIn("1/1 passages indexed", app.get_state()["ai_status"])
        self.assertFalse(app.search("semolina")["results"])
        self.assertTrue(app.search("SQLite")["results"])
        app.set_chat_history("gemini::pasta", False)
        self.drain()
        self.assertIn("3/3 passages indexed", app.get_state()["ai_status"])
        self.assertTrue(app.search("semolina")["results"])

    def test_exclusion_during_embedding_cannot_repopulate_pruned_vectors(self):
        app = self.app
        rid = self.capture()
        entered, release = Event(), Event()

        def slow_embed(texts, **kw):
            entered.set()
            release.wait(5)
            return [[1., 0.]] * len(texts)

        self.embed.side_effect = slow_embed
        with ThreadPoolExecutor() as pool:
            future = pool.submit(app.jobs.step)
            self.assertTrue(entered.wait(5))
            app.exclude_span(rid, 0, len(PROMPT), PROMPT)
            release.set()
            future.result(timeout=5)
        self.assertFalse(app._run(lambda: app.store.ai_body(rid)).strip())


if __name__ == "__main__":
    unittest.main()
