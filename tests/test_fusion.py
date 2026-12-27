from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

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
