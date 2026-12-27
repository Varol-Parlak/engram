import unittest
from unittest.mock import patch

from tests import rag_benchmark as rag


class RagBenchmarkTests(unittest.TestCase):
    def test_offline_run_imports_long_threads_and_skips_ollama(self):
        with patch.object(rag.local_model, "_post", side_effect=AssertionError("Unexpected Ollama call")):
            report = rag.run()
        self.assertEqual(report["corpus"]["conversations"], len(rag.THREADS))
        self.assertGreaterEqual(report["corpus"]["messages"], 100)
        cases = {row["case"]: row for row in report["offline"]["cases"]}
        self.assertEqual(set(cases), {case.name for case in rag.CASES})
        self.assertEqual(report["offline"]["all"]["gold_facts"], sum(len(case.facts) for case in rag.CASES))
        self.assertIsNotNone(cases["buried-english"]["ranks"][0])
        self.assertIsNotNone(cases["buried-turkish"]["ranks"][0])
        self.assertIsNone(cases["passion"]["raw_ranks"][0])
        self.assertEqual(cases["pursue"]["packed_ranks"][0], 1)
        self.assertEqual(set(cases["identifier"]["stages"]),
                         {"planning", "vector", "lexical", "answer", "verification"})
        self.assertGreater(rag._long_turn(rag.WICK).index(rag.WICK.sentence), 1400)
        self.assertGreater(rag._long_turn(rag.BAKE).index(rag.BAKE.sentence), 1400)

    def test_fact_rank_requires_both_the_revision_and_visible_evidence(self):
        rows = [dict(revision_id="gold", text="A trial wick was discussed."),
                dict(revision_id="decoy", text=rag.WICK.sentence),
                dict(revision_id="gold", text=rag.WICK.sentence)]
        self.assertEqual(rag._fact_rank(rag.WICK, rows, {rag.WICK.turn: "gold"}), 3)

    def test_citations_score_values_and_source_attribution(self):
        case = next(case for case in rag.CASES if case.name == "route-two-facts")
        sources = [dict(revision_id=rag.MOSS.turn, text=rag.MOSS.sentence),
                   dict(revision_id=rag.BRONZE.turn, text=rag.BRONZE.sentence),
                   dict(revision_id="decoy", text=rag.MOSS.sentence)]
        claims = [dict(source=1, quote="Moss Gate", text="It starts at Moss Gate."),
                  dict(source=2, quote=rag.BRONZE.sentence, text="It ends at Bronze Pier.")]
        revision_ids = {fact.turn: fact.turn for fact in case.facts}
        def response():
            return dict(sources=sources, claims=[dict(text=c["text"], kind="fact", citations=[
                dict(source=c["source"], quote=c["quote"])]) for c in claims])

        self.assertEqual(rag._score_claims(case, response(), revision_ids),
                         dict(claims=2, citations=2, valid_quotes=2, supported_claims=2, answered_facts=2, complete=True))
        claims.extend([dict(source=3, quote="Moss Gate", text="It starts at Moss Gate."),
                       dict(source=2, quote="Bronze Pier", text="It ends at Silver Pier."),
                       dict(source=2, quote="Silver Pier", text="It ends there.")])
        self.assertEqual(rag._score_claims(case, response(), revision_ids),
                         dict(claims=5, citations=5, valid_quotes=4, supported_claims=2, answered_facts=2, complete=False))

    def test_pattern_requires_multiple_citations_and_tentative_language(self):
        case = next(c for c in rag.CASES if c.name == "passion")
        rows = [dict(revision_id=f.turn, text=f.sentence) for f in case.facts]
        refs = [dict(source=i, quote=f.sentence) for i, f in enumerate(case.facts, 1)]
        claim = dict(text="Robotics seems important to you.", kind="inference", citations=refs)

        def complete(**updates):
            response = dict(sources=rows, claims=[dict(claim, **updates)])
            return rag._score_claims(case, response, {f.turn: f.turn for f in case.facts})["complete"]

        self.assertTrue(complete())
        self.assertFalse(complete(kind="fact"))
        self.assertFalse(complete(citations=refs[:1]))
        self.assertFalse(complete(text="Robotics is your passion."))

    def test_live_errors_do_not_count_as_abstentions(self):
        common = dict(sources=1, vector_hits=20, answer_completed=True, claims=0,
                      valid_quotes=0, supported_claims=0, answered_facts=0, complete=False)
        rows = [dict(common, ranks=[3]), dict(common, ranks=[]),
                dict(common, ranks=[], answer_completed=False), dict(common, ranks=[], vector_hits=None)]
        result = rag._summary(rows)
        self.assertEqual(result["abstentions"], 1)
        self.assertEqual(result["failed_vector_lookups"], 1)
        self.assertEqual(result["failed_answers"], 1)


if __name__ == "__main__":
    unittest.main()
