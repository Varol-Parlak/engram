from collections import Counter
import unittest

from tests.memory_benchmark import interval, score, summarize
from tests.memory_cases import DEV, evaluation


class BenchmarkTests(unittest.TestCase):
    def test_families_and_language_counts(self):
        cases = tuple(evaluation())
        self.assertTrue({c.family.lower() for c in DEV}.isdisjoint(c.family.lower() for c in cases))
        self.assertEqual(Counter(c.lang for c in cases), {"en": 100, "tr": 100, "mixed": 15})
        self.assertEqual(sum(not c.labels for c in cases), 45)

    def test_duplicate_evidence_gets_only_one_match(self):
        case = DEV[0]
        item = dict(quote=case.text, kind="problem", state="open", project="Cedar")
        counts = score(case, [item, dict(item, action="review")])
        self.assertEqual((counts["found"], counts["extra"], counts["exact"]), (1, 1, 1))
        stats = summarize({"en": counts}, {"en": [1]})["en"]
        self.assertEqual(stats["operations"]["create"]["exact"], 1)
        self.assertEqual(stats["operations"]["review"]["exact"], 0)
        self.assertEqual(stats["precision_ci"], interval(1, 2))
        self.assertIsNone(stats["standalone_error_ci"])

    def test_correct_quote_does_not_excuse_false_assignment(self):
        case = next(c for c in DEV if c.labels and not c.labels[0].project)
        label = case.labels[0]
        counts = score(case, [dict(quote=case.text, kind=label.kind, state=label.state, project="Cedar")])
        self.assertEqual((counts["lifecycle"], counts["false_assignment"], counts["exact"]), (1, 1, 0))
