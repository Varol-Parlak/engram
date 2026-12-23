import json
import unittest
from engram.benchmark import FIXTURE, evaluate


class TrialTests(unittest.TestCase):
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
