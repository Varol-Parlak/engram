from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from engram import answer_model, fusion
from engram.library import Library
from engram.query_planner import Plan
from engram.store import Store


class FusionTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "test.sqlite"
        self.store = self.enterContext(closing(Store(self.path)))
        self.pid = Library(self.store).project("Cedar")

    def add(self, name, text, day="2025-05-01", project=True):
        return self.store.capture(name, text, root="project:"+self.pid if project else "", written=day)

    def rows(self, plan, vectors=()):
        with closing(Store.reader(self.path)) as reader:
            evidence = fusion.Evidence(Library(reader), plan)
            return evidence.select(list(evidence.ranked(vectors, 900)), 900)

    def test_literal_beats_similar_code_and_survives_packing(self):
        text = "filler " * 500 + "ERR_QX-741B reset spool. " + "filler " * 500
        target = self.add("manual", text)
        other = self.add("other", "ERR_QX-741A instead.")
        plan = Plan(("How to fix ERR_QX-741B?", "reset spool"), literals=("ERR_QX-741B",))
        rows = self.rows(plan, [[("r:"+other, 0, .99), ("r:"+target, 0, .70)]])
        self.assertEqual(rows[0]["revision_id"], target)
        self.assertIn(rows[0]["text"], text)
        packed = answer_model._pack_source(rows[0], 1, "unrelated", 140)
        self.assertIn("ERR_QX-741B", packed["text"])

    def test_all_routes_have_identical_bounds_and_copy_limits(self):
        hidden = self.add("hidden", "Lookup AB-22 at station one.")
        sid = self.store.db.execute("SELECT source_id FROM revisions WHERE id=?", (hidden,)).fetchone()[0]
        self.store.set("chat-history:"+sid, True)
        private = self.add("private", "AB-22 at a private location.\n\nA different paragraph.")
        self.store.forget_span(private, 0, 28)
        invalid = [hidden, self.add("early", "AB-22 old", "2024-02-02"),
                   self.add("external", "AB-22 elsewhere", project=False),
                   self.add("privileged", "Developer: AB-22"), self.add("sensitive", "AB-22 password=hidden")]
        for i in range(15):
            self.add(str(i), "AB-22 reset spool.")
        self.add("second", "AB-22 flush spool.")
        plan = Plan(("AB-22",), self.pid, "2025-01-01", "2025-05-01", ("AB-22",))
        rows = self.rows(plan, [[("r:"+rid, 0, .99) for rid in invalid]])
        self.assertEqual({r["text"] for r in rows}, {"AB-22 reset spool.", "AB-22 flush spool."})
        self.assertEqual(len(rows), 2)
        self.assertEqual(self.rows(Plan(("unrelated",), literals=("AB-22",))), [])

    def test_copied_turn_with_different_windows_counts_once(self):
        body = "First window " + "middle " * 300 + "Second window"
        ids = [self.add(f"messages://conversation/{key}#turn-1", body if key == "a" else body.upper()) for key in ("a", "b")]
        rows = self.rows(Plan(("unrelated",)), [[("r:"+rid, i*1200, .97) for i, rid in enumerate(ids)]])
        self.assertEqual(len(rows), 1)

    def test_vector_chunk_anchors_inside_allowed_segment(self):
        text = "background " * 250 + "Specific craft." + " tail" * 600
        rid = self.add("long", text)
        rows = self.rows(Plan(("paraphrase",)), [[("r:"+rid, 2400, .98), ("r:"+rid, 2500, .96)]])
        self.assertEqual(len(rows), 1)
        self.assertIn("Specific craft.", rows[0]["text"])

    def test_weighted_rrf_prefers_original_semantic_over_alt_lexical(self):
        sem_hit = self.add("sem", "Distinct personal note about woodworking.")
        lex_hit = self.add("lex", "Translated keyword cobalt appears here.")
        plan = Plan(("my hobby", "cobalt"))
        rows = self.rows(plan, [[("r:" + sem_hit, 0, .82)]])
        self.assertEqual([r["revision_id"] for r in rows[:2]], [sem_hit, lex_hit])

    def test_speaker_balance_reserves_user_room_and_backfills_assistant_only(self):
        assistants = [self.store.capture(f"a{i}", f"Assistant essay {i} about cedar.", speaker="assistant",
                                         written="2025-05-01") for i in range(10)]
        users = [self.store.capture(f"u{i}", f"My short note {i} about cedar.", speaker="user",
                                    written="2025-05-01") for i in range(5)]
        plan = Plan(("cedar",))
        vectors = [[("r:" + rid, 0, 0.99 - i * 0.01) for i, rid in enumerate(assistants + users)]]
        rows = self.rows(plan, vectors)
        self.assertEqual(len(rows), 12)
        self.assertEqual(sum(r["speaker"] == "user" for r in rows), 5)
        self.assertEqual(sum(r["speaker"] == "assistant" for r in rows), 7)
        # When only assistant turns exist, all 10 backfill cleanly.
        only_assistant = self.rows(Plan(("unrelated",)), [[("r:" + rid, 0, 0.90 - i * 0.01)
                                                           for i, rid in enumerate(assistants)]])
        self.assertEqual(len(only_assistant), 10)

    def test_lexical_scan_is_bounded_and_scoped_by_project_ids(self):
        target = self.add("inside", "Shared calibration token cedar note.", project=True)
        for i in range(5):
            self.add(f"outside-{i}", f"Shared calibration token outside note {i}.", project=False)
        plan = Plan(("calibration token",), project=self.pid)
        with closing(Store.reader(self.path)) as reader:
            evidence = fusion.Evidence(Library(reader), plan)
            with patch.object(reader, "find", wraps=reader.find) as spy:
                rows = list(evidence.lexical("calibration token", 900))
        self.assertEqual([r["revision_id"] for r in rows], [target])
        call = spy.call_args.kwargs
        self.assertIsNotNone(call["limit"])
        self.assertLessEqual(call["limit"], fusion._LEXICAL_LIMIT)
        self.assertIn(target, call["ids"])

    def test_focus_surfaces_project_match_with_capped_general_hits(self):
        target = self.add("focus-hit", "Signal calibration details for Cedar.", project=True)
        for i in range(5):
            self.add(f"other-{i}", f"Signal calibration general chatter {i}.", project=False)
        plan = Plan(("signal calibration",), focus=self.pid)
        rows = self.rows(plan)
        self.assertIn(target, [r["revision_id"] for r in rows])
        self.assertEqual(rows[0]["revision_id"], target)

    def test_vectors_prefilters_scoped_project_and_date_ids(self):
        from engram.vectors import VectorIndex

        inside = self.add("inside", "Scoped vector match.", day="2025-05-01", project=True)
        outside_proj = self.add("outside-proj", "Other project match.", day="2025-05-01", project=False)
        outside_date = self.add("outside-date", "Old project match.", day="2024-01-01", project=True)
        vec_path = self.path.parent / "vectors.sqlite3"
        with closing(VectorIndex(vec_path)):
            pass
        plan = Plan(("vector match",), project=self.pid, since="2025-01-01", until="2025-12-31")
        with closing(Store.reader(self.path)) as reader:
            evidence = fusion.Evidence(Library(reader), plan)
            self.assertEqual(evidence._scoped_rids(), frozenset({inside}))
            checked = []
            orig_row = evidence.row

            def spy_row(rid):
                checked.append(rid)
                return orig_row(rid)

            def fake_search_many(self_idx, queries, *, allowed, guard, context=None):
                return [[(key, 0, 0.9) for key in ("r:" + outside_proj, "r:" + outside_date, "r:" + inside)
                         if allowed(key, "d")]]

            with patch.object(evidence, "row", side_effect=spy_row), \
                    patch("engram.fusion.intelligence.vector_path", return_value=vec_path), \
                    patch("engram.fusion.intelligence._record_validator", return_value=lambda k, d: True), \
                    patch.object(VectorIndex, "search_many", fake_search_many):
                hits = evidence.vectors(lambda: True)
        self.assertEqual(hits, [[("r:" + inside, 0, 0.9)]])
        self.assertEqual(checked, [inside])
