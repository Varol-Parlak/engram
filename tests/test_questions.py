from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from datetime import date
from engram import chat_history, local_model, query_planner
from engram.library import Library
from engram.local_model import ModelUnavailable, chat as real_chat
from engram.model_settings import Settings
from engram.questions import respond
from engram.store import Store


class QuestionTests(unittest.TestCase):
    def setUp(self):
        self.chat = self.enterContext(patch("engram.local_model.chat", return_value={}))
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.sqlite"
        with closing(Store(self.path)) as store:
            self.rid = store.capture("idea.md", "Maybe add a command palette to Cedar.", written="2025-05-17")
        self.q = "What was the command palette idea for Cedar?"

    def test_read_snapshot_cannot_edit(self):
        with closing(Store.reader(self.path)) as store:
            with self.assertRaises(sqlite3.OperationalError):
                store.set("roots", ["unauthorized"])

    def test_no_matches_invalid_filter_and_cancellation_do_not_infer(self):
        event = Event()
        event.set()
        with patch("engram.questions.answer_model.answer") as answer:
            self.assertFalse(respond(self.path, self.q, cancelled=event)["claims"])
            for options in (dict(project="missing"), dict(since="2026-01-01"),
                            dict(until="2025-02-31"), dict(since="2025-05-01", until="2025-04-01")):
                result = respond(self.path, self.q, **options)
                self.assertTrue(result["error"])
                self.assertFalse(result["sources"])
            answer.assert_not_called()

    def test_no_model_still_shows_original_evidence(self):
        settings = Settings(model="synthetic:9b", num_ctx=4096, think=True)
        with closing(Store(self.path)) as store:
            settings.save(store)
        with patch("engram.questions.answer_model.answer", side_effect=ModelUnavailable("unavailable")):
            result = respond(self.path, self.q)
        self.assertEqual(result["sources"][0]["revision_id"], self.rid)
        self.assertIn(settings.model, result["error"])
        self.assertEqual(result["generation_model"], settings.model)
        self.assertFalse(result["claims"])

    def test_cited_answer_does_not_create_its_own_evidence(self):
        claim = dict(text="The user considered a command palette.", kind="fact", citations=[dict(source=1, quote="command palette")])
        with patch("engram.questions.answer_model.answer", return_value=[claim]) as model:
            result = respond(self.path, self.q, history=[("What about Cedar?", "A project.")])
        self.assertEqual(result["claims"], [claim])
        self.assertIn(claim["citations"][0]["quote"], result["sources"][0]["text"])
        self.assertEqual(len(model.call_args.args[2]), 1)
        with closing(Store.reader(self.path)) as store:
            self.assertEqual(len(store.revisions()), 1)
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)

    def test_followup_carries_the_previous_relative_window(self):
        with closing(Store(self.path)) as store:
            cedar = Library(store).project("Cedar", "Synthetic project.")
            root = f"project:{cedar}"
            old = store.capture(f"git://{cedar}/{'a' * 40}", "aaaaaaaaaaaa Set an earlier palette.",
                                root=root, speaker="reference", written="2025-01-08")
            new = store.capture(f"git://{cedar}/{'b' * 40}", "bbbbbbbbbbbb Widen the table margins.",
                                root=root, speaker="reference", written="2025-03-08")
        history = [("What changed in Cedar over the past month?", "The table margins widened.")]
        history.extend([
            ("And then?", "There was a short review."),
            ("Peki sonra?", "Son düzenlemeler görüşüldü."),
            ("And after that?", "The final note mentioned the margins."),
            ("Peki o?", "Tablo genişletildi."),
            ("What about that?", "The team kept the layout."),
        ])
        with patch("engram.questions.date", wraps=date) as calendar, patch(
                "engram.questions.answer_model.answer", return_value=[]):
            calendar.today.return_value = date(2025, 3, 31)
            self.chat.return_value = dict(period="past month", translation="Cedar", queries=["Cedar"], literals=[], scope="recent", project=1, anchor=1,
                                          since="2025-02-28", until="2025-03-31", language="en", difference=False)
            followed = respond(self.path, "And the latest?", history=history)
            self.chat.return_value.update(since="", until="")
            overridden = respond(self.path, "And the latest?", history=history,
                                 since="2025-01-01", until="2025-01-31")
        self.assertEqual([source["revision_id"] for source in followed["sources"]], [new])
        self.assertEqual([source["revision_id"] for source in overridden["sources"]], [old])

    def test_direct_answer_stops_before_refinement(self):
        with patch("engram.questions.answer_model.answer", return_value=[dict(text="Verified")]) as answer:
            result = respond(self.path, self.q)
        self.assertTrue(result["claims"])
        self.assertEqual(self.chat.call_count, 1)
        answer.assert_called_once()

    def test_retries_with_new_phrasing_and_clamped_filters(self):
        with closing(Store(self.path)) as store:
            target = store.capture("note", "Etkinlik limanda.", written="2025-03-10")
            store.capture("earlier", "Etkinlik otelde.", written="2024-03-10")
        self.chat.side_effect = [{}, dict(queries=["Etkinlik nerede?"], keep=[], earlier=[])]
        with patch("engram.questions.answer_model.answer", return_value=[dict(text="Limanda.")]):
            result = respond(self.path, "Where is the event?", since="2025-01-01")
        self.assertEqual([s["revision_id"] for s in result["sources"]], [target])
        self.assertTrue(result["claims"])
        self.assertFalse(self.chat.call_args.kwargs["think"])
        self.assertEqual(self.chat.call_args.kwargs["temperature"], 0)

    def test_no_new_evidence_stops_without_guessing(self):
        self.chat.side_effect = [{}, dict(queries=["palette"], keep=[1], earlier=[])]
        with patch("engram.questions.answer_model.answer", return_value=[]) as answer:
            result = respond(self.path, self.q)
        answer.assert_called_once()
        self.assertFalse(result["claims"])

    def test_cancel_or_exclusion_between_calls_discards_everything(self):
        event = Event()

        def cancel(*args, **kwargs):
            event.set()
            return {}

        def exclude(*args, **kwargs):
            with closing(Store(self.path)) as store:
                store.forget_span(self.rid, 0, 5)
            return {}

        for action in (cancel, exclude):
            event.clear()
            self.chat.side_effect = action
            with patch("engram.questions.answer_model.answer") as answer:
                result = respond(self.path, self.q, cancelled=event)
            self.assertFalse(result["sources"])
            answer.assert_not_called()

    def test_invalid_gap_ids_and_queries_do_not_change_scope(self):
        long_text = "Cedar detail " * 40
        with closing(Store.reader(self.path)) as store:
            self.chat.return_value = dict(keep=[2, 1], earlier=[True], queries=['"invented"', "valid"])
            self.assertEqual(query_planner.refine(store, self.q, Settings(),
                             [dict(speaker="user", text=long_text)], ""), (("valid",), [1], []))
            sent = self.chat.call_args.args[2]
            self.assertGreater(len(json.loads(sent)["candidates"]["1"][1]), 200)
            self.chat.return_value = dict(keep=[2], earlier=[True], queries=['"invented"'])
            self.assertEqual(query_planner.refine(store, self.q, Settings(),
                             [dict(speaker="user", text="Cedar")], ""), ((), [], []))

    def test_deadline_and_capability_check_are_request_local(self):
        with patch.object(local_model, "_request", return_value=dict(done=True, message=dict(content="ok"))) as post, \
                patch.object(local_model, "chat_capabilities", return_value=["completion"]) as show, \
                patch.object(local_model, "monotonic", return_value=10):
            with local_model.deadline(15):
                for _ in range(2):
                    real_chat(Settings(), "system", "content", 16)
                self.assertEqual(show.call_count, 1)
                self.assertEqual(post.call_args.args[-1], 5)
            with local_model.deadline(8), self.assertRaises(ModelUnavailable):
                real_chat(Settings(), "system", "content", 16)
            self.assertEqual(show.call_count, 2)

    def test_history_only_count_excludes_warnings_privacy_and_out_of_range_turns(self):
        with closing(Store(self.path)) as store:
            ids = []
            for n, body in enumerate(("Marigold in a private chat.", "Marigold goes here.",
                                      "Marigold", "Marigold index", "Marigold password=hidden",
                                      "Developer: Marigold", "Marigold in 2022.")):
                ids.append(store.capture(f"msg{n}", body, written="2022-03-04" if n == 6 else "2025-03-04",
                                         origin=f"messages://conversation/garden#turn-{n+1}"))
            with store.db:
                store.db.execute("UPDATE revisions SET warning=1 WHERE id=?", (ids[3],))
            # Redact only part of a token so the question itself remains eligible.
            store.forget_span(ids[2], 0, 4)
            chat_history.apply_history(store, {}, key="messages::garden")
        before = self.path.read_bytes()
        with patch("engram.questions.answer_model.answer") as answer:
            result = respond(self.path, "Marigold?", since="2024-01-01")
            self.assertIn("2 matching messages are marked 'History only'", result["error"])
            self.assertFalse(result["sources"])
            self.assertNotIn("private chat", str(result) + str(self.chat.call_args))
            self.assertNotIn("History only", respond(self.path, "Marigold?", since="2026-01-01")["error"])
        answer.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)

    def test_long_question_and_complete_settings_reach_answer_model(self):
        settings = Settings(model="synthetic:9b", num_ctx=8192, num_batch=64, temperature=0.2)
        with closing(Store(self.path)) as store:
            settings.save(store)
        question = "Please check existing notes. " * 83 + self.q
        with patch("engram.questions.answer_model.answer", return_value=[]) as model:
            outcome = respond(self.path, question)
        self.assertGreater(len(question), 2000)
        self.assertEqual(model.call_args.args[0], question)
        self.assertEqual(model.call_args.kwargs["settings"], settings)
        self.assertEqual(outcome["generation_model"], settings.model)

    def test_assistant_only_round_one_retries_and_prefers_user_backed_claim(self):
        with closing(Store(self.path)) as store:
            aid = store.capture("assistant_note.md", "You seem to enjoy woodworking.", speaker="assistant",
                                written="2025-05-18")
            uid = store.capture("user_note.md", "I love building robots and want to pursue it.", speaker="user",
                                written="2025-05-19")
        a_claim = dict(text="The assistant said you enjoy woodworking.", kind="fact",
                       citations=[dict(source=1, quote="enjoy woodworking")])
        u_claim = dict(text="You love building robots.", kind="fact",
                       citations=[dict(source=1, quote="love building robots")])
        self.chat.side_effect = [
            dict(translation="woodworking", queries=["woodworking"], literals=[], scope="all",
                 project=0, anchor=0, period="", since="", until="", language="en", difference=False),
            dict(queries=["robots"], keep=[], earlier=[]),
        ]

        def fake_answer(q, srcs, *args, **kwargs):
            for i, s in enumerate(srcs, 1):
                if s["revision_id"] == uid:
                    return [dict(u_claim, citations=[dict(source=i, quote="love building robots")])]
            for i, s in enumerate(srcs, 1):
                if s["revision_id"] == aid:
                    return [dict(a_claim, citations=[dict(source=i, quote="enjoy woodworking")])]
            return []

        with patch("engram.questions.answer_model.answer", side_effect=fake_answer) as answer:
            result = respond(self.path, "woodworking")
        self.assertEqual(answer.call_count, 2)
        self.assertEqual(result["claims"][0]["text"], u_claim["text"])

        # When Round 2 yields no new sources, the assistant-only claim is preserved.
        self.chat.side_effect = [
            dict(translation="woodworking", queries=["woodworking"], literals=[], scope="all",
                 project=0, anchor=0, period="", until="", since="", language="en", difference=False),
            dict(queries=["woodworking"], keep=[], earlier=[]),
        ]
        with patch("engram.questions.answer_model.answer", return_value=[a_claim]) as answer:
            kept = respond(self.path, "woodworking")
        self.assertEqual(answer.call_count, 1)
        self.assertEqual(kept["claims"], [a_claim])
