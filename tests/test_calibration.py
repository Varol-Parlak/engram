import unittest
from unittest.mock import patch

from engram import local_model
from engram.calibration import evaluate


class CalibrationTests(unittest.TestCase):
    def test_compares_search_paths_and_reports_embedding_coverage(self):
        data = {
            "notes": [
                {"id": "first", "text": "Purple iris"},
                {"id": "second", "text": "Backup snapshot"},
                {"id": "third", "text": "Forgotten ribbon"},
            ],
            "projects": [{"name": "Garden", "description": "Seed catalog", "aliases": ["Plant list"]}],
            "queries": [
                {"query": "iris", "target": "first"},
                {"query": "yedek", "target": "second"},
                {"query": "lost marker", "target": "third"},
            ],
        }
        documents = {
            "Purple iris": [1, 0, 0],
            "Backup snapshot": [0, 1, 0],
            "Forgotten ribbon": [0, 0, 1],
            "Garden\nPlant list\nSeed catalog": [-1, -1, -1],
        }
        queries = {"iris": documents["Purple iris"], "yedek": documents["Backup snapshot"],
                   "lost marker": documents["Forgotten ribbon"]}

        def embed(texts, *, query=False):
            vectors = queries if query else documents
            return [vectors[text] for text in texts]

        with patch.object(local_model, "embed", side_effect=embed) as mocked_embed:
            result = evaluate(data)

        self.assertEqual(result["notes"], 3)
        self.assertEqual(result["project_cards"], 1)
        self.assertEqual(result["queries"], 3)
        self.assertEqual(result["top3"], {"keyword": 1, "concept": 2, "hybrid": 3})
        self.assertEqual(result["embedding_dimensions"], [3])
        self.assertEqual(result["coverage"], {"total": 4, "indexed": 4, "pending": 0, "failed": 0})
        self.assertEqual(result["queries_with_vector_candidates"], 3)
        self.assertEqual(set(result["median_query_ms"]), result["top3"].keys())
        self.assertEqual(mocked_embed.call_count, 4)
