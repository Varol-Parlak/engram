import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram import local_model, model_settings as models
from engram.store import Store


class ModelSettingsTests(unittest.TestCase):
    def test_generation_defaults(self):
        self.assertEqual(models.DEFAULT.model, "qwen3.5:9b")
        self.assertFalse(models.DEFAULT.think)
        self.assertEqual(models.DEFAULT.options(1200), dict(
            num_gpu=33, num_ctx=16384, num_batch=128, temperature=0.0, num_predict=1200))

    def test_preferences_survive_restart_without_changing_embedding_model(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "engram.sqlite"
            store = Store(path)
            try:
                self.assertEqual(models.Settings.from_store(store), models.DEFAULT)
                custom = models.Settings("other:7b", 12288, 64, 0.3, True)
                custom.save(store)
            finally:
                store.close()
            store = Store(path)
            try:
                self.assertEqual(models.Settings.from_store(store), custom)
                self.assertNotIn("num_gpu", custom.options(500))
                self.assertEqual(local_model.EMBED_MODEL, "nomic-embed-text:latest")
                store.set("generation_settings", {"num_batch": "broken"})
                self.assertEqual(models.Settings.from_store(store), models.DEFAULT)
            finally:
                store.close()

    def test_reject_invalid_values(self):
        for args in (dict(num_ctx=0), dict(num_batch=True), dict(temperature=float("nan")),
                     dict(model="x:cloud"), dict(model="a:9b-cloud"), dict(think=1),
                     dict(model=""), dict(temperature=-1), dict(num_batch=2000)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                models.Settings(**args)

    def test_local_generation_models_only(self):
        names = ["local:1", "vec:2", "remote:cloud", "remote:9b-cloud", "alias:3", "alias:4"]
        rows = [{"name": name} for name in names]
        rows[-1]["remote_host"] = "remote"
        info = [{"capabilities": ["completion", "tools"]}, {"capabilities": ["embedding"]},
                {"capabilities": ["completion"], "remote_model": "remote"}]
        with patch.object(local_model, "_request", return_value={"models": rows}) as get, \
                patch.object(local_model, "_post", side_effect=info) as post:
            self.assertEqual(local_model.installed_models(), ["local:1"])
        get.assert_called_once_with("GET", "/api/tags", None, 5)
        self.assertEqual(post.call_count, 3)

    def test_replaced_remote_alias_never_receives_evidence(self):
        with patch.object(local_model, "_request", return_value={
                "capabilities": ["completion"], "remote_host": "remote"}) as request:
            with self.assertRaises(local_model.ModelUnavailable):
                local_model.suggest("Maybe add a slider.", [])
            self.assertEqual(request.call_count, 1)
            self.assertEqual(request.call_args.args[1], "/api/show")
            self.assertEqual(json.loads(request.call_args.args[2]), {"model": "qwen3.5:9b"})

    def test_status_detects_even_small_cpu_fallback(self):
        row = dict(name="local", size=2**30, context_length=8192)
        with patch.object(local_model, "_request", return_value={"models": [row]}):
            self.assertEqual(local_model.model_status("other"), ("other · Idle / not loaded", False))
            self.assertEqual(local_model.model_status("local"), ("local · Loaded · GPU placement unknown", False))
            row["size_vram"] = row["size"] - 1
            status, uses_cpu = local_model.model_status("local")
            self.assertTrue(uses_cpu)
            self.assertNotIn("100%", status)
            row["size_vram"] += 1
            status, uses_cpu = local_model.model_status("local")
            self.assertFalse(uses_cpu)
            self.assertIn("100% GPU · 1.00 GiB VRAM · 8192 ctx", status)

    def test_review_splits_at_passage_boundaries_and_never_thinks(self):
        settings = models.Settings(num_ctx=4096, num_batch=64, temperature=0.2, think=True)
        self.enterContext(patch.object(local_model, "chat_capabilities", return_value=["completion"]))
        lines = [f"Maybe add a different size slider for project {i}." for i in range(310)]
        with patch.object(local_model, "_post", return_value={
                "done": True, "message": {"content": '{"proposals":[]}'}}) as post:
            local_model.suggest("\n".join(lines), [], settings)
        self.assertGreater(post.call_count, 1)
        sent = []
        for call in post.call_args_list:
            payload = call.args[1]
            self.assertEqual(payload["model"], "qwen3.5:9b")
            self.assertFalse(payload["think"])
            self.assertEqual(payload["options"], dict(num_gpu=33, num_batch=64, num_ctx=4096,
                                                     num_predict=1365, temperature=0.2))
            content = payload["messages"][1]["content"]
            self.assertLessEqual(models.estimate_tokens(content),
                                 models.input_budget(settings, local_model._SYSTEM, 1365))
            sent.extend(json.loads(content)["passages"].values())
        self.assertEqual(sent, lines)

    def test_oversize_indivisible_passage_is_not_silently_truncated(self):
        with patch.object(local_model, "_post") as post, self.assertRaises(local_model.ModelError):
            local_model.suggest("Maybe add " + "button " * 2000, [], models.Settings(num_ctx=2048))
        post.assert_not_called()
