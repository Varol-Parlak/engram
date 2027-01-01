import json
import unittest
from unittest.mock import patch

from engram import local_model, model_settings


CEDAR = {"id": "cedar", "name": "Cedar", "aliases": ["Studio"]}
ORBIT = {"id": "orbit", "name": "Orbit", "aliases": ["Studio"]}


def proposal(quote, *, kind="task", state="open", project_id="cedar"):
    return {"quote": quote, "title": quote, "kind": kind, "state": state, "project_id": project_id}


def chat_response(*rows):
    return {"done": True, "message": {"content": json.dumps({"proposals": rows})}}


def classification(passage, label="task", subject=""):
    return dict(passage=passage, label=label, subject=subject)


class LocalModelTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(local_model, "chat_capabilities", return_value=["completion"]))

    def test_embeddings_use_explicit_task_prefixes(self):
        with patch.object(local_model, "EMBED_MODEL", "nomic-embed-text:latest"), \
                patch.object(local_model, "_post", return_value={"embeddings": [[1, 0.5]]}) as post:
            self.assertEqual(local_model.embed(["Cedar"], query=True), [[1.0, 0.5]])
            self.assertEqual(local_model.embed(["Cedar"]), [[1.0, 0.5]])
        self.assertEqual([call.args[0] for call in post.call_args_list], ["/api/embed"] * 2)
        self.assertEqual([call.args[1]["input"] for call in post.call_args_list], [
            ["search_query: Cedar"], ["search_document: Cedar"],
        ])
        self.assertTrue(all(call.args[1]["model"] == "nomic-embed-text:latest" for call in post.call_args_list))
        self.assertTrue(all(call.args[1]["truncate"] is False for call in post.call_args_list))

    def test_invalid_embeddings_raise(self):
        for vectors in ([], [[0]], [[True]], [[float("inf")]], [[float("nan")]], [[10**400]], [[1], [1, 2]]):
            with self.subTest(vectors=vectors), patch.object(local_model, "_post", return_value={"embeddings": vectors}):
                with self.assertRaises(local_model.ModelError):
                    local_model.embed(["Cedar"] * (2 if len(vectors) == 2 else 1))

    def test_post_uses_fixed_loopback_and_does_not_follow_redirects(self):
        with patch.object(local_model.http.client, "HTTPConnection") as connect:
            connection = connect.return_value
            connection.getresponse.return_value.status = 302
            with self.assertRaises(local_model.ModelError):
                local_model.embed(["Cedar"])
        connect.assert_called_once_with("127.0.0.1", 11434, timeout=30)
        connection.request.assert_called_once()
        connection.close.assert_called_once()

    def test_connection_failure_does_not_expose_server_details(self):
        with patch.object(local_model.http.client, "HTTPConnection") as connect:
            connection = connect.return_value
            connection.request.side_effect = TimeoutError("sensitive text")
            with self.assertRaisesRegex(local_model.ModelUnavailable, "localhost Ollama"):
                local_model.embed(["Cedar"])
        connection.close.assert_called_once()

    def test_missing_model_is_unavailable(self):
        with patch.object(local_model.http.client, "HTTPConnection") as connect:
            connect.return_value.getresponse.return_value.status = 404
            with self.assertRaises(local_model.ModelUnavailable):
                local_model.embed(["Cedar"])

    def test_embed_profile_adapts_prefixes_and_thresholds_by_model(self):
        with patch.object(local_model, "EMBED_MODEL", "qwen3-embedding:0.6b"), \
                patch.object(local_model, "_post", return_value={"embeddings": [[1, 0.5]]}) as post:
            local_model.embed(["Cedar"], query=True)
            local_model.embed(["Cedar"], query=False)
        self.assertEqual([call.args[1]["input"] for call in post.call_args_list], [["Cedar"], ["Cedar"]])
        qwen = local_model.embed_profile("qwen3-embedding:0.6b").thresholds
        nomic = local_model.embed_profile("nomic-embed-text:latest").thresholds
        self.assertLess(qwen.semantic_min, nomic.semantic_min)
        self.assertLess(qwen.context_min, nomic.context_min)
        self.assertEqual(local_model.embed_label(), "Qwen3 Embedding")
        self.assertEqual(local_model.embed_label("nomic-embed-text:latest"), "Nomic")
        self.assertEqual(local_model.embed_label("custom-embed:v1"), "custom-embed")

    def test_calibrate_thresholds_derives_ordered_cutoffs_or_returns_none_when_flat(self):
        n = len(local_model._CALIBRATION_PAIRS)

        def separated(texts, *, query=False):
            # Each pair shares a strong positive component (~0.80) and mild shared baseline (~0.20).
            vectors = []
            for i in range(len(texts)):
                vec = [0.2] * n
                vec[i] = 1.0 if query else 0.9
                vectors.append(vec)
            return vectors

        calibrated = local_model.calibrate_thresholds(separated)
        self.assertIsNotNone(calibrated)
        self.assertLessEqual(calibrated.search_min, calibrated.semantic_min)
        self.assertLess(calibrated.semantic_min, calibrated.strong_min)
        self.assertLess(calibrated.strong_min, calibrated.context_min)

        flat = local_model.calibrate_thresholds(lambda texts, *, query=False: [[1.0, 0.0] for _ in texts])
        self.assertIsNone(flat)
