"""Exercise the desktop service and its real queue without requiring Ollama."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from engram import ask_retrieval, local_model, model_settings, preferences
from engram.store import Store
from engram.web_server import EngramService, EngramWebServer

PROMPT = "Maybe add a command palette to Cedar."


def suggestion(_settings, _system, content, *_args, **_kwargs):
    context = json.loads(content)
    passage = next(p for p in context["passages"] if p["status"] == "NEW" and p["text"] == PROMPT)
    return {"proposals": [dict(title="command palette", category="idea", project=context["projects"][0]["id"],
                               action="create", target="none",
                               evidence=[dict(passage=passage["id"], quote=PROMPT, role="proposal")])]}


def wait_for(predicate):
    deadline = monotonic() + 8
    while monotonic() < deadline:
        if predicate():
            return
        sleep(0.02)
    raise AssertionError("Timed out waiting for the AI worker")


class WebJobsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "app"
        self.idle = self.enterContext(patch("engram.windows.idle", return_value=False))
        self.battery = self.enterContext(patch("engram.windows.on_battery", return_value=False))
        self.load = self.enterContext(patch("engram.windows.heavy_load", return_value=False))
        self.embed = self.enterContext(patch.object(local_model, "embed", side_effect=lambda texts, **kw: [[1., 0.]] * len(texts)))
        self.chat = self.enterContext(patch.object(local_model, "chat", return_value={"proposals": []}))
        self.enterContext(patch.object(local_model, "installed_models", return_value=["cedar:8b"]))
        self.enterContext(patch.object(local_model, "model_status", return_value=("80% GPU · CPU fallback", True)))
        self.app = self.enterContext(closing(EngramService(self.home, background=False)))

    def capture(self, app=None):
        app = app or self.app
        app.save_project("Cedar")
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
                app.store.set("index_chats_only", True)
                app._sync_chats()
                app.jobs.invalidate(capture=True)
                return rid
            return app._run(save)

        first, second = add(1), add(2)
        self.drain()
        self.assertFalse(app.get_status()["context_progress"]["total"])
        self.idle.return_value = True
        self.load.return_value = True
        self.assertFalse(app.jobs.step())
        self.load.return_value = False
        with app._ai_reader():
            self.assertFalse(app.jobs.step())
        self.chat.return_value = {"description": "An eligible description."}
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
            self.assertTrue(entered.wait(3))
            with app._ai_reader():
                self.assertTrue(app.jobs.active.cancelled.is_set())
                app._run(lambda: app.store.forget_span(first, 0, 7))
                release.set()
                future.result(timeout=5)
        self.assertFalse(app._run(lambda: app.queue.context_totals()["running"]))
        self.assertTrue(app._run(lambda: app.store.ai_segments(second)))

    def test_worker_consumes_manual_http_request_while_paused_and_on_battery(self):
        self.battery.return_value = True
        self.chat.side_effect = suggestion
        with EngramWebServer(self.home.parent / "http") as server:
            def request(path, payload=None):
                data = None if payload is None else json.dumps(payload).encode()
                headers = {"X-Engram-Token": server.token, "Content-Type": "application/json"}
                with urlopen(Request(server.origin + "/api/" + path, data, headers), timeout=5) as response:
                    return json.load(response)

            request("status/ai/toggle", {})
            rid = self.capture(server.service)
            request("search/suggest", {"revision_id": rid})
            wait_for(lambda: request("state")["review_count"] == 1)
            self.assertEqual(request("state")["manual_review"]["source"], rid)
            proposal, = request("review")["proposals"]
            self.assertEqual(proposal["incoming"][0]["quote"], PROMPT)
            self.assertEqual(request("status")["ai_waiting"], 0)
            self.assertIn("CPU fallback", request("state")["model_warning"])
            self.assertTrue(server.service._run(lambda: server.service.library.proposals[proposal["id"]]["review_only"]))
            self.embed.assert_not_called()
            request("review/accept", {"proposal_id": proposal["id"]})
            self.assertEqual(request("projects")["all_items"][0]["title"], "command palette")

    def test_independent_outages_and_retries_with_real_vector_index(self):
        app = self.app
        self.capture()
        self.chat.side_effect = local_model.ModelUnavailable("offline")
        self.drain()
        state = app.get_status()
        self.assertIn("Unavailable", state["generation_status"])
        self.assertEqual((state["ai_waiting"], state["ai_failed"], state["index_progress"]), (1, 0, 100))
        self.assertIn("2/2 passages", state["ai_status"])
        first_index = app.get_state()["index_revision"]
        self.assertGreater(first_index, 0)
        self.assertEqual(app.search("navigation aid", semantic=True)["mode"], "Words + vectors")
        self.chat.side_effect = suggestion
        self.embed.side_effect = local_model.ModelUnavailable("offline")
        app.save_project("Second")
        app.retry_ai()
        self.drain()
        self.assertEqual(app.get_state()["review_count"], 1)
        self.assertIn("Unavailable", app.get_state()["ai_status"])
        self.assertEqual(app.get_state()["index_revision"], first_index)
        app.reindex()
        self.embed.side_effect = local_model.ModelError("unusable")
        self.drain()
        self.assertIn("1 need retry", app.get_state()["ai_status"])
        self.embed.side_effect = lambda texts, **kw: [[1., 0.]] * len(texts)
        app.reindex()
        self.drain()
        self.assertIn("3/3 passages", app.get_state()["ai_status"])
        self.assertGreater(app.get_state()["index_revision"], first_index)

    def test_stale_inflight_results_after_pause_edit_model_change_and_exclusion(self):
        app = self.app
        rid = self.capture()
        app.jobs.dirty = False
        for edit in (app.toggle_ai, lambda: app.save_project("Another"),
                     lambda: app.save_model(dict(model="cedar:8b", num_ctx=4096, num_batch=32, temperature=0.2)),
                     lambda: app.exclude_span(rid, 0, len(PROMPT))):
            started, release = Event(), Event()

            def classify(*args, **kwargs):
                started.set()
                if not release.wait(5):
                    raise TimeoutError
                return suggestion(*args, **kwargs)

            self.chat.side_effect = classify
            app.jobs.dirty = False  # Exercise an in-flight classification on each edit.
            with ThreadPoolExecutor(max_workers=1) as worker:
                future = worker.submit(app.jobs.step)
                try:
                    self.assertTrue(started.wait(5))
                    self.assertEqual(app.get_status()["ai_waiting"], 1)
                    edit()
                finally:
                    release.set()
                future.result(timeout=5)
            self.assertFalse(app.get_review()["proposals"])
            self.assertEqual(app._run(lambda: app.queue.totals()["pending"]), 1)
            if app.get_status()["background_ai_paused"]:
                self.assertFalse(app.jobs.step())
                app.toggle_ai()
        self.chat.reset_mock()
        self.drain()
        self.chat.assert_not_called()
        self.assertEqual(app.get_status()["ai_waiting"], 0)

    def test_bad_result_is_visible_and_retryable_and_does_not_block_others(self):
        app = self.app
        rid = self.capture()
        app._run(lambda: app.store.capture("other.md", "A second note about Cedar."))
        self.chat.side_effect = [{"proposals": [{"invalid": True}]}, {"proposals": []}]
        self.drain()
        failure, = app.get_ai_failures()["failures"]
        self.assertEqual((failure["revision_id"], failure["operation"]), (rid, "classify"))
        self.assertEqual(app._run(lambda: app.queue.totals()["complete"]), 1)
        self.chat.side_effect = suggestion
        app.retry_ai(rid, "classify")
        self.drain()
        self.assertEqual(app.get_status()["ai_failed"], 0)
        self.assertEqual(app.get_state()["review_count"], 1)

    def test_history_preview_rechecks_privacy_after_sampling_on_a_reader(self):
        app = self.app
        rid = self.capture()

        def sample(queue, library, **filters):
            self.assertIsNot(queue.store, app.store)
            self.assertIs(library.store, queue.store)
            app.exclude_span(rid, 0, len(PROMPT), PROMPT)
            return [rid], [PROMPT], {"eligible": 1}

        with patch("engram.work_queue.WorkQueue.historical", sample), self.assertRaisesRegex(ValueError, "permissions"):
            app.preview_history()
        self.assertIsNone(app._history_preview)
        self.assertEqual(app._ai_readers, 0)

    def test_historical_jobs_pause_resume_and_cancel(self):
        app = self.app
        self.capture()
        def clear():
            with app.store.db as db:
                db.execute("DELETE FROM ai_jobs")

        app._run(clear)
        preview = app.preview_history()
        self.assertEqual(preview["selected_count"], 1)
        app.start_history(preview["preview_id"])
        app.toggle_history()
        self.drain()
        self.assertEqual(app.get_status()["rescan"]["state"], "paused")
        self.chat.assert_not_called()
        app.toggle_history()
        self.assertEqual(app.get_status()["rescan"]["state"], "active")
        app.cancel_history()
        self.drain()
        self.assertEqual(app.get_status()["rescan"]["state"], "cancelled")
        preview = app.preview_history()
        self.assertEqual(preview["selected_count"], 1)
        app.start_history(preview["preview_id"])
        self.chat.side_effect = suggestion
        self.drain()
        self.assertEqual(app.get_status()["rescan"], dict(state="complete", total=1, complete=1))
        self.assertTrue(app._run(lambda: next(iter(app.library.proposals.values()))["review_only"]))

    def test_preference_jobs_run_with_independent_approved_evidence(self):
        app = self.app

        def seed():
            for n, quote in enumerate(("I started my work at seven in the morning.", "I started early again today.")):
                rid = app.store.capture(f"{n}.md", quote, written=f"2025-03-0{n + 1}", uncertain=False)
                app.library.queue_local(rid, [dict(title=quote, quote=quote, kind="note", state="mentioned", project_id=None)])
                app.library.accept(next(iter(app.library.proposals)))

        app._run(seed)

        def classify(_settings, system, *_args, **_kwargs):
            if system == preferences.SYSTEM:
                return {"choices": [{"choice": "morning_work", "evidence": [1, 2]}]}
            return {"proposals": []}

        self.chat.side_effect = classify
        self.drain()
        proposal, = app.get_review()["proposals"]
        self.assertEqual(proposal["title"], "Usually works in the morning")
        self.assertEqual(len(proposal["incoming"]), 2)
        self.assertEqual(app.get_status()["ai_failed"], 0)

    def test_interrupted_claim_is_recovered_on_restart_and_disabled_session_sends_nothing(self):
        app = self.app
        rid = self.capture()
        app._run(app.queue.claim)
        app.close()
        with closing(EngramService(self.home, local_ai=False)) as disabled:
            self.assertIsNone(disabled._ai_thread)
            self.assertFalse(disabled.jobs.step())
            self.assertEqual(disabled._run(lambda: disabled.queue.totals()["pending"]), 1)
        self.chat.assert_not_called()
        self.embed.assert_not_called()
        with closing(EngramService(self.home, background=False)) as reopened:
            self.assertTrue(reopened.jobs.step())
            self.assertTrue(self.embed.called)
            self.assertTrue(reopened.jobs.step())
            self.assertEqual(reopened._run(lambda: reopened.queue.totals()["complete"]), 1)
            self.assertEqual(reopened.search()["results"][0]["id"], rid)

    def test_capture_rechecks_approval_and_wakes_indexing(self):
        app = self.app
        notes = self.home.parent / "inbox"
        notes.mkdir()
        (notes / "test.md").write_text(PROMPT, encoding="utf-8")
        app.add_folder(str(notes))
        self.drain()
        app._tick_scan()
        self.assertEqual(app.get_status()["pending_files"], 1)
        scanner = app.scanners[str(notes.resolve())]
        scan = scanner.scan

        def pause_during_scan(*args):
            result = scan(*args)
            app.toggle_pause()
            app._tick_scan()  # A concurrent request is ignored while already scanning.
            return result

        with patch.object(scanner, "scan", side_effect=pause_during_scan):
            app._tick_scan()
        self.assertFalse(app.search()["results"])
        app.toggle_pause()
        app._tick_scan()
        self.assertEqual(app.get_status()["ai_waiting"], 1)
        self.drain()
        self.assertIn("1/1 passages", app.get_status()["ai_status"])
        self.assertEqual(app.get_status()["ai_waiting"], 0)

    def test_long_note_keeps_one_claim_after_indexing(self):
        app = self.app
        app.save_model(dict(model="cedar:8b", num_ctx=4096, num_batch=64, temperature=0.0))
        text = " ".join(f"Step {i} documents a possible improvement to the Cedar command palette."
                        for i in range(80))
        app._run(lambda: app.store.capture("long.md", text))
        self.assertTrue(app.jobs.step())
        self.assertTrue(self.embed.called)
        self.chat.assert_not_called()
        self.assertTrue(app.jobs.step())
        self.assertEqual(self.chat.call_count, 1)
        self.assertEqual(app._run(lambda: app.queue.totals()["running"]), 1)
        self.assertFalse(app.get_review()["proposals"])
        self.drain()
        self.assertGreater(self.chat.call_count, 1)
        self.assertEqual(app._run(lambda: app.queue.totals()["complete"]), 1)
        self.assertEqual(app._run(lambda: sum(e["action"] == "Propose" for e in app.library.events)), 1)

    def test_exclusion_during_embedding_cannot_repopulate_pruned_vectors(self):
        app = self.app
        rid = self.capture()
        started, release = Event(), Event()

        def block(texts):
            started.set()
            if not release.wait(5):
                raise TimeoutError
            return [[1., 0.]] * len(texts)

        self.embed.side_effect = block
        with ThreadPoolExecutor(max_workers=1) as worker:
            future = worker.submit(app.jobs.step)
            try:
                self.assertTrue(started.wait(5))
                app.exclude_span(rid, 0, len(PROMPT))
            finally:
                release.set()
            future.result(timeout=5)
        self.drain()
        self.assertIn("1/1 passages", app.get_state()["ai_status"])
        self.assertEqual(app.get_state()["index_progress"], 100)
        self.assertEqual(app.search("palette")["results"][0]["body"], PROMPT)
        self.assertTrue(all(PROMPT not in text for text in self.embed.call_args.args[0]))

    def test_large_archive_can_pause_during_reconciliation_and_resume_across_pages(self):
        app = self.app
        with closing(Store(app.db_path)) as importer, importer.capture_batch():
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

    def test_embeddings_finish_before_background_classification(self):
        app = self.app
        app._run(lambda: app.store.capture("long.md", "More notes on the project. " * 3100))
        self.assertTrue(app.jobs.step())
        self.assertTrue(app.jobs.pending)
        self.assertTrue(app.jobs.step())
        self.assertFalse(app.jobs.pending)
        self.chat.assert_not_called()
        self.assertTrue(app.jobs.step())
        self.assertTrue(self.chat.called)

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
        # Picking the next batch while pending > 0 must preserve counts instead of resetting text.
        work = app._run(app.jobs._pick)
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

    def test_embeddings_accept_moderate_battery_and_memory_load_while_classification_waits(self):
        app = self.app
        self.capture()
        self.battery.side_effect = lambda *, below=101: 35 < below
        self.load.side_effect = lambda *, memory_limit=90: 92 >= memory_limit
        self.drain()
        self.assertTrue(self.embed.called)
        self.chat.assert_not_called()
        self.assertEqual(app.get_state()["index_progress"], 100)
        self.assertEqual(app.get_status()["ai_waiting"], 1)
        self.embed.reset_mock()
        app.save_project("Next")
        self.battery.side_effect = lambda *, below=101: 19 < below
        self.assertFalse(app.jobs.step())
        self.battery.side_effect = lambda *, below=101: 25 < below
        self.load.side_effect = lambda *, memory_limit=90: 95 >= memory_limit
        self.assertFalse(app.jobs.step())
        self.embed.assert_not_called()
        self.chat.assert_not_called()

    def test_close_releases_active_claim_without_waiting_for_ollama(self):
        app = self.app
        self.capture()
        self.assertTrue(app.jobs.step())
        self.assertTrue(self.embed.called)
        started, release = Event(), Event()

        def classify(*args, **kwargs):
            started.set()
            if not release.wait(5):
                raise TimeoutError
            return suggestion(*args, **kwargs)

        self.chat.side_effect = classify
        with ThreadPoolExecutor(max_workers=1) as worker:
            future = worker.submit(app.jobs.step)
            try:
                self.assertTrue(started.wait(5))
                app.close()
                with closing(Store.reader(app.db_path)) as reader:
                    state, = reader.db.execute("SELECT state FROM ai_jobs").fetchone()
                    self.assertEqual(state, "pending")
            finally:
                release.set()
            future.result(timeout=5)
        with closing(EngramService(self.home, background=False)) as reopened:
            self.assertEqual(reopened.get_state()["review_count"], 0)
            self.assertTrue(reopened.jobs.step())
            self.assertTrue(reopened.jobs.step())
            self.assertEqual(reopened.get_state()["review_count"], 1)

    def test_privacy_pause_blocks_manual_requests_and_retry_until_resumed(self):
        app = self.app
        rid = self.capture()
        app.suggest_revision(rid)
        app._run(lambda: app.store.set("privacy_pause", "Review this backup before allowing AI."))
        app.reindex()
        app.retry_ai()
        with self.assertRaises(ValueError):
            app.suggest_revision(rid)
        self.assertFalse(app.jobs.step())
        self.chat.assert_not_called()
        self.embed.assert_not_called()
        app.toggle_ai()
        self.drain()
        self.assertTrue(self.chat.called)
        self.assertTrue(self.embed.called)

    def test_conversation_import_uses_saved_model_and_preserves_evidence(self):
        app = self.app
        app.save_project("Cedar")
        with self.assertRaisesRegex(ValueError, "2,048"):
            app.save_model(dict(model="cedar:8b", num_ctx=2047, num_batch=64, temperature=0.25))
        self.assertEqual(app.get_model()["model"], model_settings.DEFAULT.model)
        settings = dict(model="cedar:8b", num_ctx=4096, num_batch=64, temperature=0.25, think=True)
        app.save_model(settings)
        reply = "A keyboard shortcut could open it."
        source = self.home.parent / "chats.json"
        original = json.dumps([dict(uuid="thread", name="Cedar planning", chat_messages=[
            dict(uuid="prompt", sender="human", text=PROMPT, created_at="2025-01-02T10:00:00Z"),
            dict(uuid="reply", sender="assistant", text=reply, created_at="2025-01-02T10:01:00Z"),
        ])]).encode()
        source.write_bytes(original)
        self.drain()
        app.import_chat(str(source))
        self.assertEqual(app.get_status()["ai_waiting"], 2)

        def classify(settings, system, content, *args, **kwargs):
            if any(p["text"] == PROMPT and p["status"] == "NEW" for p in json.loads(content)["passages"]):
                return suggestion(settings, system, content, *args, **kwargs)
            return {"proposals": []}

        self.chat.side_effect = classify
        self.drain()
        self.assertIn("3/3 passages", app.get_state()["ai_status"])
        self.assertEqual(self.chat.call_count, 2)
        self.assertTrue(all(call.args[0] == model_settings.Settings(**settings) for call in self.chat.call_args_list))
        proposal, = app.get_review()["proposals"]
        self.assertIn(settings["model"], proposal["provenance"])
        rid = proposal["incoming"][0]["revision_id"]
        self.assertEqual([row["body"] for row in app.get_thread(rid)["turns"]], [PROMPT, reply])
        app.review_accept(proposal["id"])
        item, = app.get_projects()["all_items"]
        self.assertTrue(any(row["id"] == "i:" + item["id"] for row in app.search('"command palette"')["results"]))
        self.assertEqual(source.read_bytes(), original)
        app.close()
        with closing(EngramService(self.home, background=False)) as reopened:
            saved = reopened.get_model()
            self.assertEqual({key: saved[key] for key in settings}, settings)
            self.assertEqual(reopened.get_thread(rid)["selected_id"], rid)
            self.assertFalse(reopened.get_status()["background_ai_paused"])

    def test_organizer_includes_backlog_and_indexes_new_cards_without_rescanning_chats(self):
        app = self.app
        self.capture()
        self.chat.side_effect = suggestion
        self.drain()
        self.assertEqual(app.get_state()["review_count"], 1)
        result = app.save_automation({"organize": True})
        self.assertEqual((result["filed"], result["review_count"]), (1, 0))
        self.assertTrue(app.get_automation()["organizing"])
        new = "Cedar needs a map."
        app._run(lambda: app.store.capture("map.md", new))
        self.chat.side_effect = None
        self.chat.return_value = {"proposals": [dict(
            title="a map", category="idea", project="p1", action="create", target="none",
            evidence=[dict(passage=0, quote=new, role="proposal")])]}
        app.jobs.step()
        self.assertIn("4/4 passages", app.get_state()["ai_status"])
        with patch.object(Store, "ai_body", side_effect=AssertionError("Archive rescanned")):
            self.drain()
        self.assertIn("5/5 passages", app.get_state()["ai_status"])
        self.assertEqual(len(app.get_projects()["all_items"]), 2)
        self.assertEqual(app.get_state()["review_count"], 0)
        self.assertIn("background pass", self.chat.call_args.args[1])
        app.save_automation({"organize": False})
        self.assertFalse(app.get_state()["organizing"])

    def test_history_only_excludes_both_turns_from_vectors_ask_search_and_memory(self):
        app = self.app
        source = self.home.parent / "history.json"
        source.write_text(json.dumps([dict(id="dinner", messages=[
            dict(role="user", content="How do I make pasta?"),
            dict(role="assistant", content="Use boiling water and semolina.")]),
            dict(id="work", messages=[dict(role="user", content="I prefer offline backups.")])]))
        app.import_chat(str(source))
        self.drain()
        self.assertTrue(app.search("semolina")["results"])
        self.assertIn("3/3 passages", app.get_state()["ai_status"])
        before = app.get_state()["privacy_revision"]
        app.save_automation(dict(organize=True, index_chats_only=True, filter_one_offs=True))
        self.assertGreater(app.get_state()["privacy_revision"], before)
        self.drain()
        self.assertIn("1/1 passages", app.get_state()["ai_status"])
        self.assertFalse(app.search("semolina")["results"])
        self.assertFalse(app.search('"pasta"')["results"])
        self.assertTrue(app.search("backups")["results"])
        chat, = app.get_conversations("pasta")["conversations"]
        self.assertTrue(chat["history_only"])
        self.assertEqual(len(chat["turns"]), 2)
        hits = [("r:" + turn["id"], 0, 1) for turn in chat["turns"]]
        self.assertFalse(app._run(lambda: ask_retrieval.retrieve(app.library, "semolina pasta", semantic=hits)))
        for turn in chat["turns"]:
            with self.assertRaises(ValueError):
                app.suggest_revision(turn["id"])
        app.set_chat_history(chat["key"], False)
        app.import_chat(str(source))
        self.drain()
        self.assertTrue(app.search("semolina")["results"])
        self.assertIn("3/3 passages", app.get_state()["ai_status"])
        self.assertFalse(app.get_conversations("pasta")["conversations"][0]["history_only"])

    def test_index_only_parks_chat_proposals_and_future_jobs_but_files_notes(self):
        app = self.app
        app.save_project("Cedar")
        path = self.home.parent / "chat.json"
        path.write_text(json.dumps([dict(id="first", messages=[dict(role="user", content=PROMPT)])]))
        self.chat.side_effect = suggestion
        app.import_chat(str(path))
        self.drain()
        self.assertEqual(app.get_state()["review_count"], 1)
        self.chat.reset_mock()
        app.save_automation(dict(organize=True, index_chats_only=True, filter_one_offs=True))
        self.assertEqual(app.get_state()["review_count"], 0)
        self.assertFalse(app.get_projects()["all_items"])
        path.write_text(json.dumps([
            dict(id="food", messages=[dict(role="user", content="Makarna nasıl yapılır?"),
                                      dict(role="assistant", content="Tencerede su kaynatın.")]),
            dict(id="later", messages=[dict(role="user", content="How do I configure Cedar?")]),
            dict(id="multiple", messages=[dict(role="user", content="How to make soup?"),
                                          dict(role="user", content="I prefer lentils.")])]))
        app.import_chat(str(path))
        self.drain()
        self.chat.assert_not_called()
        self.assertEqual(app.get_automation()["history_messages"], 2)
        self.assertFalse(app.search("Tencerede")["results"])
        self.assertTrue(app.search("configure")["results"])
        self.assertTrue(app.search("soup")["results"])
        app._run(lambda: app.store.capture("work.md", PROMPT, root="notes"))
        app._run(lambda: app.jobs.invalidate(capture=True))
        self.drain()
        self.assertEqual(self.chat.call_count, 1)
        self.assertEqual(len(app.get_projects()["all_items"]), 1)
        self.assertEqual(app.get_state()["review_count"], 0)
        app.close()
        with closing(EngramService(self.home, background=False)) as reopened:
            self.assertEqual(reopened.get_state()["review_count"], 0)
            self.assertEqual(reopened.get_status()["ai_waiting"], 0)
            self.assertEqual(reopened.get_automation()["history_messages"], 2)

    def test_organizer_handles_history_but_respects_manual_review(self):
        app = self.app
        rid = self.capture()
        app.save_automation({"organize": True})
        def historical():
            with app.store.db as db:
                db.execute("DELETE FROM ai_jobs WHERE revision_id=?", (rid,))
            app.queue.start_rescan([rid])
        app._run(historical)
        self.chat.side_effect = suggestion
        self.drain()
        self.assertEqual(app.get_status()["rescan"]["complete"], 1)
        self.assertFalse(app.get_review()["proposals"])
        self.assertEqual(len(app.get_projects()["all_items"]), 1)
        entry = "Consider shorter names"
        rid = app._run(lambda: app.store.capture("other.md", entry))
        self.chat.side_effect = None
        self.chat.return_value = {"proposals": [dict(
            title="shorter names", category="idea", project="none", action="create", target="none",
            evidence=[dict(passage=0, quote=entry, role="proposal")])]}
        app.suggest_revision(rid)
        self.drain()
        self.assertEqual(app.get_state()["review_count"], 1)
        self.assertEqual(len(app.get_projects()["all_items"]), 1)

    def test_organizer_optional_assistant_reports_stay_accessible_outside_review_count(self):
        app = self.app
        app.save_automation({"organize": True})
        app._run(lambda: app.store.capture("reply.md", "Add an offline map", speaker="assistant"))
        self.chat.return_value = {"proposals": [dict(
            title="offline map", category="idea", project="none", action="review", target="none",
            evidence=[dict(passage=0, quote="offline map", role="proposal")])]}
        self.drain()
        self.assertEqual(app.get_state()["review_count"], 0)
        self.assertEqual(app.get_review()["optional"], 1)
        self.assertEqual(app.get_review()["proposals"], [])
        proposal, = app.get_review(optional=True)["proposals"]
        self.assertIn("assistant", proposal["provenance"])
        app.save_automation({"organize": False})
        self.assertEqual(app.get_review()["proposals"], [proposal])

    def test_automation_is_used_only_for_eligible_background_work(self):
        app = self.app
        app._run(lambda: app.store.capture("auto.md", PROMPT))
        self.chat.return_value = {"proposals": [dict(
            title="command palette", category="idea", project="none", action="create", target="none",
            evidence=[dict(passage=0, quote=PROMPT, role="proposal")])]}
        with patch("engram.policy.stats", return_value={"enabled": True}):
            self.drain()
            self.assertEqual(app.get_state()["review_count"], 0)
            self.assertEqual(app.get_projects()["all_items"][0]["title"], "command palette")
            manual = "Maybe add a help menu to Cedar."
            rid = app._run(lambda: app.store.capture("manual.md", manual))
            self.chat.return_value = {"proposals": [dict(
                title="help menu", category="idea", project="none", action="create", target="none",
                evidence=[dict(passage=0, quote=manual, role="proposal")])]}
            app.suggest_revision(rid)
            self.drain()
            self.assertEqual(app.get_review()["proposals"][0]["title"], "help menu")
            self.assertEqual(len(app.get_projects()["all_items"]), 1)

    def test_restore_resets_queue_and_model_and_disables_startup(self):
        app = self.app
        self.capture()
        backup = self.home.parent / "saved.sqlite"
        app.backup(str(backup))
        app._run(lambda: app.store.set("startup", True))
        app.save_model(dict(model="cedar:8b", num_ctx=4096, num_batch=32, temperature=0.2))
        with app._ai_reader(), self.assertRaisesRegex(ValueError, "busy"):
            app.restore(str(backup))
        with patch("engram.windows.set_startup") as startup:
            app.restore(str(backup))
            startup.assert_called_once_with(False)
        self.assertEqual(app.get_model()["model"], model_settings.DEFAULT.model)
        self.assertTrue(app.get_status()["paused"])
        self.assertEqual(app.get_status()["ai_waiting"], 1)
        self.assertGreater(app.get_state()["privacy_revision"], 0)
