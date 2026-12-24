import json
import unittest
from unittest.mock import patch

from engram.benchmark import FIXTURE, evaluate
from engram.model_settings import DEFAULT


class TrialTests(unittest.TestCase):
    def test_tentative_promotion_is_counted_even_after_a_correct_match(self):
        note = dict(id="a", text="Maybe try a calendar.", split="eval",
                    items=[dict(anchor="calendar", tentative=True, kind="idea", project_id=None)])
        proposals = [dict(quote=note["text"], kind="idea", state="suggested", project_id=None),
                     dict(quote=note["text"], kind="task", state="open", project_id=None)]
        for order in (proposals, proposals[::-1]):
            with patch("engram.local_model.suggest", return_value=order):
                result = evaluate(dict(notes=[note], queries=[], projects=[]), live=True)
            self.assertEqual((result["found"], result["tentative_promoted"]), (1, 1))

    def test_live_and_offline_use_the_same_scoring_and_different_classifiers(self):
        note = dict(id="a", text="Maybe try a calendar.", split="eval",
                    items=[dict(anchor="calendar", tentative=True, kind="idea", project_id=None)])
        data = dict(notes=[note], queries=[], projects=[])
        with patch("engram.local_model.suggest", return_value=[]) as suggest:
            offline = evaluate(data)
            suggest.assert_not_called()
            live = evaluate(data, live=True)
            suggest.assert_called_once_with(note["text"], [])
        self.assertEqual((offline["classifier"], live["classifier"]), ("rules", DEFAULT.model))
        self.assertEqual((offline["found"], live["found"]), (1, 0))
        self.assertEqual(offline["expected"], live["expected"])

    def test_split_and_queries(self):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        notes = data["notes"]
        self.assertEqual(len({n["id"] for n in notes}), len(notes))
        for split in ("tune", "eval"):
            result = evaluate(data, split)
            self.assertEqual(result["notes"], 25)
            self.assertEqual(result["queries"], 20 if split == "eval" else 0)
            self.assertLessEqual(result["found"], result["expected"])
            self.assertLessEqual(result["correct_project"], result["filed"])
        self.assertEqual(len(data["queries"]), 20)
