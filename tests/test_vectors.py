from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import engram
from engram.vectors import Document, VectorIndex


class FakeModelError(Exception):
    pass


class FakeModelUnavailable(FakeModelError):
    pass


class VectorIndexTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "vectors.sqlite3"
        self.model = SimpleNamespace(EMBED_MODEL="synthetic-v1", ModelError=FakeModelError,
                                     ModelUnavailable=FakeModelUnavailable,
                                     embed=Mock(side_effect=self.embed))
        self.enterContext(patch.object(engram, "local_model", self.model, create=True))
        self.index = VectorIndex(self.path)
        self.addCleanup(self.index.close)

    @staticmethod
    def embed(texts, *, query=False):
        if query:
            return [[12, 0]]
        if "bad" in texts:
            raise FakeModelError("invalid input")
        return [[3, 4] if text.startswith("near") else [-1, 0] for text in texts]

    def test_batched_search_recovers_a_record_outside_first_120_in_one_scan(self):
        self.index.sync({**{f"r:{i}": "near" for i in range(121)}, "r:target": "different"})
        self.model.embed.reset_mock()
        self.model.embed.side_effect = lambda texts, query: [[3, 4], [-1, 0]]
        sql = []
        self.index.db.set_trace_callback(sql.append)
        first, second = self.index.search_many(["question", "paraphrase"])
        self.model.embed.assert_called_once_with(["question", "paraphrase"], query=True)
        self.assertEqual(sum("SELECT key, offset, vector" in q for q in sql), 1)
        self.assertEqual(len(first), 120)
        self.assertNotIn("r:target", {hit[0] for hit in first})
        self.assertEqual(second[0][0], "r:target")

    def test_persists_float32_vectors_and_returns_ranked_cosine(self):
        records = {"r:short": "near", "r:other": "different"}
        self.assertEqual(self.index.sync(records), {"total": 2, "indexed": 2, "pending": 0, "failed": 0})
        blob = self.index.db.execute("SELECT vector FROM chunks WHERE key='r:short'").fetchone()[0]
        self.assertEqual(blob, struct.pack("<2f", 0.6, 0.8))
        self.assertNotIn(b"different", self.path.read_bytes())
        reopened = VectorIndex(self.path)
        self.addCleanup(reopened.close)
        self.model.embed.reset_mock()
        self.assertEqual(reopened.sync(records)["indexed"], 2)
        self.model.embed.assert_not_called()
        hits = reopened.search("query")
        self.assertEqual([hit[:2] for hit in hits], [("r:short", 0), ("r:other", 0)])
        self.assertAlmostEqual(hits[0][2], 0.6)
        self.assertAlmostEqual(hits[1][2], -1.0)

    def test_unicode_chunks_overlap_and_sync_resumes_with_a_limit(self):
        body = ("İ🙂" * 1420) + "son"
        records = {"r:long": body}
        self.assertEqual(self.index.sync(records, limit=0),
                         {"total": 3, "indexed": 0, "pending": 3, "failed": 0})
        self.model.embed.assert_not_called()
        self.assertEqual(self.index.sync(records, limit=1)["pending"], 2)
        self.model.embed.assert_called_once_with([body[:1400]])
        self.assertEqual(self.index.sync(records, limit=2)["pending"], 0)
        self.model.embed.assert_called_with([body[1200:2600], body[2400:]])
        self.assertEqual([hit[1] for hit in self.index.search("query")], [0, 1200, 2400])

    def test_context_is_repeated_without_shifting_offsets_or_persisting_the_prefix(self):
        body = "a" * 1400 + "end"
        self.index.sync({"r:a": Document(body, "private prefix")})
        self.model.embed.assert_called_once_with(["private prefix\n" + body[:1400],
                                                  "private prefix\n" + body[1200:]])
        self.assertNotIn(b"private prefix", self.path.read_bytes())
        self.assertEqual([hit[1] for hit in self.index.search("query")], [0, 1200])
        self.index.sync({"r:a": Document(body, "changed")}, limit=0)
        self.assertEqual(self.index.search("query"), [])

    def test_diverse_lookup_limits_one_long_message_before_applying_global_limit(self):
        self.index.sync({"r:a": "long" * 5000, "r:b": "other"})
        hits = self.index.search("query", limit=3, diverse=True)
        self.assertEqual([hit[:2] for hit in hits], [("r:a", 0), ("r:a", 2400), ("r:b", 0)])

    def test_replaces_changed_project_and_removes_orphans_before_inference(self):
        self.index.sync({"p:a": "near", "r:b": "near"})
        self.assertEqual(self.index.sync({"p:a": "changed"}, limit=0),
                         {"total": 1, "indexed": 0, "pending": 1, "failed": 0})
        self.assertEqual(self.index.search("query"), [])
        self.index.sync({"p:a": "changed"})
        self.assertEqual(self.index.search("query"), [("p:a", 0, -1.0)])
        self.index.remove(iter(["p:a", "missing"]))
        self.assertEqual(self.index.search("query"), [])
        self.index.sync({"r:c": "near"})
        self.index.clear()
        self.assertEqual(self.index.search("query"), [])

    def test_model_change_invalidates_cached_vectors_even_with_zero_limit(self):
        records = {"r:a": "near"}
        self.index.sync(records)
        self.model.EMBED_MODEL = "synthetic-v2"
        self.assertEqual(self.index.search("query"), [])
        self.assertEqual(self.index.sync(records, limit=0)["pending"], 1)
        self.assertEqual(self.index.search("query"), [])
        self.assertEqual(self.index.sync(records)["indexed"], 1)
        self.model.EMBED_FINGERPRINT = "new-weights"
        self.assertEqual(self.index.search("query"), [])
        self.assertEqual(self.index.sync(records, limit=0)["pending"], 1)

    def test_failed_chunks_are_isolated_and_retried_on_source_change(self):
        records = {"r:a": "bad", "r:b": "near"}
        self.assertEqual(self.index.sync(records), {"total": 2, "indexed": 1, "pending": 0, "failed": 1})
        self.assertEqual(self.model.embed.call_count, 4)
        self.model.embed.reset_mock()
        self.assertEqual(self.index.sync(records)["failed"], 1)
        self.model.embed.assert_not_called()
        self.assertEqual(self.index.sync({**records, "r:a": "fixed"})["indexed"], 2)

    def test_failed_chunks_can_be_retried_without_rebuilding(self):
        records = {"r:a": "bad", "r:b": "near"}
        self.index.sync(records)
        self.index.retry_failed()
        self.model.embed.reset_mock(side_effect=True)
        self.model.embed.return_value = [[1, 0]]
        self.assertEqual(self.index.sync(records), {"total": 2, "indexed": 2, "pending": 0, "failed": 0})
        self.model.embed.assert_called_once_with(["bad"])

    def test_unavailable_model_leaves_chunks_pending_and_aborts_without_retry(self):
        records = {"r:a": "near", "r:b": "different"}
        self.model.embed.side_effect = FakeModelUnavailable("offline")
        with self.assertRaises(FakeModelUnavailable):
            self.index.sync(records)
        self.model.embed.assert_called_once()
        self.assertEqual(self.index.sync(records, limit=0),
                         {"total": 2, "indexed": 0, "pending": 2, "failed": 0})
        self.model.embed.side_effect = self.embed
        self.assertEqual(self.index.sync(records)["indexed"], 2)

    def test_remove_during_embedding_does_not_revive_removed_record(self):
        second_index = VectorIndex(self.path)
        self.addCleanup(second_index.close)

        def remove_during_embed(texts):
            second_index.remove(["r:a"])
            return self.embed(texts)

        self.model.embed.side_effect = remove_during_embed
        self.assertEqual(self.index.sync({"r:a": "near"})["total"], 0)
        self.model.embed.assert_called_once()

    def test_search_scores_before_allowed_and_preserves_tie_order(self):
        vectors = {
            "top_blocked": [1, 0],
            "tie_b": [0.8, 0.6],
            "tie_c": [0.8, 0.6],
            "tie_d": [0.8, 0.6],
            "low": [-1, 0],
        }

        def embed(texts, *, query=False):
            return [[1, 0]] if query else [vectors[text] for text in texts]

        self.model.embed.side_effect = embed
        self.index.sync({
            "r:a": "top_blocked",
            "r:b": "tie_b",
            "r:c": "tie_c",
            "r:d": "tie_d",
            "r:z": "low",
        })
        checked = []

        def allowed(key, _checksum):
            checked.append(key)
            return key != "r:a"

        hits = self.index.search("query", limit=2, allowed=allowed)
        self.assertEqual([key for key, _, _ in hits], ["r:b", "r:c"])
        self.assertEqual(checked, ["r:a", "r:b", "r:c"])
        self.assertAlmostEqual(hits[0][2], 0.8)
        self.assertAlmostEqual(hits[1][2], 0.8)

    def test_calibrated_thresholds_persist_per_signature_and_reset_on_model_change(self):
        from engram.local_model import EmbedThresholds, embed_profile

        measured = EmbedThresholds(0.31, 0.35, 0.48, 0.61)
        self.model.calibrate_thresholds = Mock(return_value=measured)
        self.index.sync({"r:a": "near"})
        self.assertEqual(self.index.thresholds(), embed_profile("synthetic-v1").thresholds)
        self.assertEqual(self.index.calibrate(), measured)
        self.assertEqual(self.index.thresholds(), measured)
        # Second calibrate reuses stored values without re-running the embedder.
        self.assertEqual(self.index.calibrate(), measured)
        self.model.calibrate_thresholds.assert_called_once()
        # Changing the embedder invalidates the cached thresholds.
        self.model.EMBED_MODEL = "nomic-embed-text:latest"
        self.assertEqual(self.index.thresholds(), embed_profile("nomic-embed-text:latest").thresholds)
        self.index.sync({"r:a": "near"}, limit=0)
        self.assertIsNone(self.index.db.execute("SELECT value FROM properties WHERE name='thresholds'").fetchone())
