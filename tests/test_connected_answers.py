"""End-to-end evidence checks independent of Ollama availability."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from engram import answer_model, ask_retrieval, intelligence, local_model, monitor, observations, questions, timeline, views
from engram.library import Library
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
        self.lib = Library(self.store)
        self.pid = self.lib.project("Cedar")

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
        self.lib.rebuild()
        self.store.rebuild()
        self.assertTrue(self.store.find("jonquil"))
        with patch.object(answer_model, "answer", return_value=[]) as answer:
            result = questions.respond(self.db, "What did we choose for Cedar?", history=[("Previous?", secret)])
            self.assertTrue(any(safe in row["text"] for row in result["sources"]))
            self.assertNotIn("jonquil", str(answer.call_args))
        self.assertNotIn("jonquil", str(intelligence.snapshot(self.lib)))
        with patch.object(local_model, "_post") as post:
            for text in (secret, "My password=do-not-send"):
                self.assertFalse(questions.respond(self.db, text)["sources"])
            post.assert_not_called()

    def test_graph_neighbor_and_decision_retirement_match_views(self):
        def item(path, title, kind, state):
            rid = self.store.capture(path, title)
            return self.lib.manual(title, kind, state, self.pid, revision_id=rid, quote=title)

        old = item("a", "Zinc housing", "decision", "decided")
        new = item("b", "Brass casing", "decision", "decided")
        task = item("c", "Inspect threads", "task", "open")
        self.lib.link(new, old, "supersedes", project_id=self.pid, evidence=self.lib.items[new]["evidence"])
        self.lib.link(task, new, "implements", project_id=self.pid, evidence=self.lib.items[task]["evidence"])
        rows = ask_retrieval.retrieve(self.lib, "Brass casing", project=self.pid)
        self.assertIn(task, {r["item_id"] for r in rows if r["revision_id"]})
        self.assertTrue(any(r["item_id"] == old and "superseded" in r["label"].lower() for r in rows))
        history = timeline.overview(self.lib, self.pid)
        self.assertTrue(any(e["label"] == "Superseded decision" for e in history["entries"]))
        views.generate_library(self.root / "views", self.lib)
        page, = (self.root / "views" / "Projects").glob("*.md")
        self.assertIn("State: superseded", page.read_text(encoding="utf8"))
        self.assertIn("implements", page.read_text(encoding="utf8"))

    def test_branch_switch_and_readme_change_keep_dated_evidence(self):
        folder = self.root / "Cedar"
        def scan(sha, text):
            commit = dict(sha=sha * 40, written="2025-01-02", subject="Add audio input")
            doc = (folder / "README.md", text, "2025-01-01")
            list(monitor.apply_updates(self.lib, monitor.Scan(folders=[(folder, doc, [commit])])))
        scan("a", "The first interface.")
        scan("b", "The newer interface.")
        scan("b", "The newer interface.")
        profile = observations.profile(self.lib, self.pid)
        self.assertEqual(len(profile), 3)
        self.assertEqual([r["historical"] for r in profile], [False, True, False])
        self.assertIn("bbbb", profile[-1]["quote"])
        self.assertIn("Historical", str(timeline.overview(self.lib, self.pid)["entries"]))
        self.store.forget_span(profile[1]["revision_id"], 0, len(profile[1]["quote"]))
        self.assertNotIn("first interface", str(observations.profile(self.lib, self.pid)))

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
