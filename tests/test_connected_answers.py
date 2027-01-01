"""End-to-end evidence checks independent of Ollama availability."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from engram import answer_model, intelligence, local_model, questions
from engram.model_settings import DEFAULT
from engram.store import Store


class ConnectedTests(TestCase):
    def setUp(self):
        self.enterContext(patch("engram.local_model.chat", return_value={}))
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = self.root / "engram.sqlite"
        self.store = Store(self.db)
        self.addCleanup(self.store.close)

    def test_question_epoch_guards_late_answer_and_stale_history(self):
        secret = "My bicycle codeword is jonquil."
        safe = "We chose SQLite for Cedar."
        body = secret + " " + safe
        rid = self.store.capture("personal", body)
        self.store.capture("copied", "Copied! " + body)

        def forget(*args, **kwargs):
            self.store.forget_span(rid, 0, len(secret))
            return [dict(text=secret, quote=secret, source=1)]

        with patch.object(answer_model, "answer", side_effect=forget):
            late = questions.respond(self.db, "What is my bicycle codeword?")
        self.assertEqual((late["sources"], late["claims"]), ([], []))
        self.store.rebuild()
        self.assertTrue(self.store.find("jonquil"))
        with patch.object(answer_model, "answer", return_value=[]) as answer:
            result = questions.respond(self.db, "What did we choose for Cedar?", history=[("Previous?", secret)])
            self.assertTrue(any(safe in row["text"] for row in result["sources"]))
            self.assertNotIn("jonquil", str(answer.call_args))
        self.assertNotIn("jonquil", str(intelligence.snapshot(self.store)))
        with patch.object(local_model, "_post") as post:
            for text in (secret, "My password=do-not-send"):
                self.assertFalse(questions.respond(self.db, text)["sources"])
            post.assert_not_called()

    def test_verifier_vetoes_wrong_meaning_and_separates_missing_parts(self):
        source = dict(text="The draft suggests silver.", label="Draft", written="", speaker="assistant")
        claim = dict(text="You approved silver.", kind="fact", citations=[dict(source=1, quote=source["text"])])
        chat = [{"claims": [claim]}, {"keep": [], "difference": False, "missing": ""}]
        with patch.object(local_model, "chat", side_effect=chat):
            self.assertEqual(answer_model.answer("What did I approve?", [source], [], verify=True), [])
        claim["text"] = "The draft suggests silver."
        chat[1] = dict(keep=[1], difference=False, missing="who approved the purchase")
        with patch.object(local_model, "chat", side_effect=chat):
            result = answer_model.answer("What was suggested and who approved?", [source], [], verify=True)
            self.assertIn("who approved", result[0]["missing"])

    def test_difference_uses_both_quotes_instead_of_generated_calculation(self):
        claims = [dict(quote=f"Run took {x} minutes.", text="It was 7 minutes.", source=i)
                  for i, x in enumerate((34, 42), 1)]
        sources = [dict(text=c["quote"], speaker="user", written="", source=c["source"]) for c in claims]
        claims = [dict(text=c.pop("text"), kind="fact", citations=[c]) for c in claims]
        data = dict(question="What was the difference?", sources=sources, history=[])
        with patch.object(local_model, "chat", return_value=dict(keep=[1, 2], difference=True, missing="")):
            result = answer_model._verify(data, claims, DEFAULT)
        self.assertIn("8 minutes", result[0]["text"])
        self.assertEqual([c["source"] for c in result[0]["citations"]], [1, 2])
        self.assertFalse(answer_model._difference(claims[:1], False))
        self.assertFalse(answer_model._difference([claims[0], dict(claims[1], citations=[dict(source=2, quote="42 hours")])], False))

    def test_difference_selects_original_inputs_only(self):
        data = dict(question="What was the difference?", history=[], sources=[
            dict(text=f"Trial ran for {n} minutes.", speaker="user", written="", source=i)
            for i, n in enumerate((42, 34), 1)])
        with patch.object(local_model, "chat", return_value={"inputs": ["1", "2"]}):
            result = answer_model._comparison_inputs(data, DEFAULT)
            self.assertIn("8 minutes", result[0]["text"])
            self.assertEqual([c["source"] for c in result[0]["citations"]], [1, 2])
        with patch.object(local_model, "chat", return_value={"inputs": ["2", "2"]}):
            self.assertFalse(answer_model._comparison_inputs(data, DEFAULT))
