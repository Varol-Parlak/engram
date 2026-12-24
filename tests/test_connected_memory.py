"""Structured classification, stable memory identities and graph replay."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram import classifier, intelligence, local_model
from engram.library import Library
from engram.store import Store
from tests.classification_fixtures import submit


class ConnectedMemoryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "fixture.db")
        self.addCleanup(self.store.close)
        self.library = Library(self.store)
        self.project = self.library.project("Cedar", "Offline tiles")

    def capture(self, body, day, *, origin=None, speaker="user", thread=None):
        return self.store.capture(origin or day + ".md", body, root=origin or day,
                                  written=day, uncertain=False, speaker=speaker, thread=thread)

    def test_same_passage_can_support_independent_memories_and_retry_is_idempotent(self):
        text = "We chose SQLite, so build migrations and add rollback tests."
        rid = self.capture(text, "2025-01-01")
        entries = [
            dict(title="SQLite", kind="decision", state="decided", quote="We chose SQLite",
                 role="adoption", scope="Storage", project_id=self.project),
            dict(title="migrations", kind="task", state="open", quote="build migrations",
                 project_id=self.project),
            dict(title="rollback tests", kind="task", state="open", quote="add rollback tests",
                 project_id=self.project),
        ]
        self.assertEqual(submit(self.library, rid, *entries), 3)
        for proposal in list(self.library.proposals):
            self.library.accept(proposal)
        original = {item["title"]: item["id"] for item in self.library.items.values()}
        duplicate = self.capture(text, "2025-01-02")
        self.assertEqual(submit(self.library, duplicate, *entries), 0)
        reopened = self.capture("The migrations stopped working.", "2025-03-01")
        verified = self.capture("I verified the migrations finish.", "2025-02-01")
        task = original["migrations"]
        submit(self.library, verified, dict(title="migrations", quote="I verified the migrations finish.",
                                           kind="task", state="done", action="update", target_id=task,
                                           project_id=self.project, role="verification", strength="verified"))
        self.library.accept(next(iter(self.library.proposals)))
        submit(self.library, reopened, dict(title="migrations", quote="The migrations stopped working.",
                                           kind="task", state="open", action="update", target_id=task,
                                           project_id=self.project, role="observation"))
        self.library.accept(next(iter(self.library.proposals)))
        rebuilt = Library(self.store)
        self.assertEqual(rebuilt.items[task]["state"], "open")
        self.assertEqual([e["revision_id"] for e in rebuilt.items[task]["evidence"]], [rid, verified, reopened])
        self.assertEqual(rebuilt.items[original["rollback tests"]]["state"], "open")
        self.assertEqual(len(rebuilt.items[original["rollback tests"]]["evidence"]), 1)

    def test_scope_reversal_creates_three_dated_decisions(self):
        decisions = []
        dependent = self.library.manual("implement storage", "task", "open", self.project)
        for day, label, prior in (("2025-01-01", "SQLite", None), ("2025-02-01", "JSON", "SQLite"),
                                  ("2025-03-01", "SQLite", "JSON")):
            text = f"We choose {label}."
            rid = self.capture(text, day)
            relations = [dict(type="supersedes", target_id=decisions[-1])] if prior else []
            submit(self.library, rid, dict(title=label, kind="decision", state="decided", quote=text,
                                           project_id=self.project, role="adoption", scope="Storage",
                                           question="What should hold the map tiles?", relations=relations))
            proposal, = self.library.proposals.values()
            if label == "JSON":
                self.assertEqual(proposal["dependent_items"], [dependent])
            decisions.append(self.library.accept(proposal["id"]))
            if prior is None:
                self.library.link(dependent, decisions[-1], "implements", project_id=self.project)
        rebuilt = Library(self.store)
        self.assertEqual(len(set(decisions)), 3)
        self.assertEqual([i["id"] for i in rebuilt.current_decisions(self.project)], decisions[-1:])
        self.assertEqual([i["id"] for i in rebuilt.task_review(dependent)], decisions[:1])
        self.assertEqual(rebuilt.items[dependent]["state"], "open")
        edges = [r for r in rebuilt.relationships.values() if r["type"] == "supersedes"]
        self.assertEqual([(r["source_id"], r["target_id"]) for r in edges], [(decisions[1], decisions[0]),
                                                                              (decisions[2], decisions[1])])

    def test_excluding_completion_restores_open_state_and_keeps_rename(self):
        start = self.capture("Build the migrations.", "2025-01-01")
        item = self.library.manual("migrations", "task", "open", self.project,
                                   revision_id=start, quote="Build the migrations.")
        complete = self.capture("I verified the migrations.", "2025-02-01")
        submit(self.library, complete, dict(title="migrations", kind="task", state="done",
                                           action="update", target_id=item, project_id=self.project,
                                           quote="I verified the migrations.", role="verification", strength="verified"))
        self.library.accept(next(iter(self.library.proposals)))
        self.library.manual("Schema migrations", "task", "done", self.project, item_id=item)
        self.store.forget_span(complete, 0, len("I verified the migrations."))
        rebuilt = Library(self.store)
        self.assertEqual((rebuilt.items[item]["title"], rebuilt.items[item]["state"]), ("Schema migrations", "open"))
        self.assertEqual([e["revision_id"] for e in rebuilt.items[item]["evidence"]], [start])
        self.assertTrue(self.store.find("verified"))

    def test_unusable_candidates_need_retry_and_empty_results_are_valid(self):
        rid = self.capture("A useful retained sentence.", "2025-01-01")
        context = self.library.prompt(rid)[1]
        with patch("engram.local_model.chat", return_value={"proposals": [dict(invalid=True)]}):
            with self.assertRaises(local_model.ModelError):
                classifier.suggest(context)
        with patch("engram.local_model.chat", return_value={"proposals": []}):
            self.assertEqual(classifier.suggest(context), [])

    def test_correction_examples_retract_after_undo(self):
        rid = self.capture("sqlite migrations", "2025-01-01")
        submit(self.library, rid, dict(title="sqlite migrations", quote="sqlite migrations"))
        item = self.library.accept(next(iter(self.library.proposals)))
        self.library.manual("schema migrations", "idea", "suggested", None, item_id=item)
        seq = self.library.history()[0]["seq"]
        self.assertTrue(intelligence.correction_examples(self.library, "migrations"))
        self.library.undo(seq)
        self.assertFalse(intelligence.correction_examples(Library(self.store), "migrations"))

    def test_quote_mismatch_is_quarantined_even_with_automation_enabled(self):
        rid = self.capture("Keep the migration draft.", "2025-01-01")
        context = self.library.prompt(rid)[1]
        response = {"proposals": [{"category": "idea", "title": "migration draft", "action": "create",
                                   "project": "none", "target": "none",
                                   "evidence": [{"passage": 0, "quote": "Ship the migration.", "role": "proposal"}]}]}
        with patch("engram.local_model.chat", return_value=response):
            proposals = classifier.suggest(context)
        with patch("engram.policy.stats", return_value={"enabled": True}):
            self.assertEqual(self.library.queue_local(rid, proposals, context=context), 1)
        proposal, = self.library.proposals.values()
        self.assertTrue(proposal["review_only"])
        self.assertEqual(proposal["evidence"][0]["quote"], "Keep the migration draft.")
        self.assertFalse(self.library.items)

    def test_stale_update_can_attach_evidence_without_forking_the_task(self):
        item = self.library.manual("migration tests", "task", "open", self.project)
        rid = self.capture("Postpone the migration tests.", "2025-02-01")
        submit(self.library, rid, dict(title="migration tests", kind="task", state="postponed", action="update",
                                      target_id=item, quote="Postpone the migration tests.", project_id=self.project))
        proposal, = self.library.proposals
        self.library.manual("migration tests", "task", "cancelled", self.project, item_id=item)
        with self.assertRaisesRegex(ValueError, "target changed"):
            self.library.accept(proposal)
        self.assertEqual(self.library.accept(proposal, operation="attach"), item)
        self.assertEqual(self.library.items[item]["state"], "cancelled")
        self.assertEqual(len(self.library.items), 1)

    def test_bound_reference_may_assess_open_task_without_closing_it(self):
        initial = self.capture("Implement tile export.", "2025-01-01")
        submit(self.library, initial, dict(title="tile export", kind="task", state="open",
                                          quote="Implement tile export.", project_id=self.project))
        task = self.library.accept(next(iter(self.library.proposals)))
        self.store.set("observed-head:" + self.project, ["tile-export"])
        observation = self.store.capture(f"git://{self.project}/tile-export", "Document tile export components.",
                                         root="project:" + self.project, speaker="reference",
                                         written="2025-02-01", uncertain=False)
        submit(self.library, observation, dict(title="tile export", kind="task", state="open",
                                              quote="Document tile export components.", action="update",
                                              target_id=task, project_id=self.project, role="report",
                                              assessment="likely_complete", strength="reported"))
        self.library.accept(next(iter(self.library.proposals)))
        item = self.library.items[task]
        self.assertEqual((item["state"], item["assessment"], item["speaker"]), ("open", "likely_complete", "user"))
        self.assertEqual(item["evidence"][-1]["speaker"], "reference")
        self.store.set("observed-head:" + self.project, ["other-branch"])
        rebuilt = Library(self.store)
        self.assertIsNone(rebuilt.items[task]["assessment"])
        self.assertEqual(rebuilt.items[task]["evidence"][-1]["revision_id"], observation)

    def test_adoption_links_both_exact_passages_only_on_the_selected_branch(self):
        assistant = self.capture("I suggest SQLite storage.", "2025-01-01", speaker="assistant",
                                 thread=("conversation", "option-a", ""))
        self.capture("I suggest YAML or JSON.", "2025-01-02", speaker="assistant",
                     thread=("conversation", "option-b", ""))
        approval = self.capture("Yes, choose it.", "2025-01-03",
                                thread=("conversation", "approval", "option-a"))
        submit(self.library, assistant, dict(title="SQLite storage", kind="solution", state="suggested",
                                             quote="I suggest SQLite storage.", role="proposal", strength="reported"))
        suggestion = self.library.accept(next(iter(self.library.proposals)))
        branch = self.library.prompt(approval)[1]["windows"][0]["passages"]
        self.assertEqual([p["revision_id"] for p in branch], [assistant, approval])
        submit(self.library, approval, dict(title="choose it", kind="decision", state="decided",
                                            quote="Yes, choose it.", role="adoption",
                                            relations=[dict(type="adopts", target_id=suggestion)]))
        decision = self.library.accept(next(iter(self.library.proposals)))
        relationship, = [r for r in self.library.relationships.values() if r["type"] == "adopts"]
        self.assertEqual((relationship["source_id"], relationship["target_id"]), (decision, suggestion))
        self.assertEqual({e["revision_id"] for e in relationship["evidence"]}, {assistant, approval})
        self.assertEqual(self.library.items[suggestion]["speaker"], "assistant")
        self.assertEqual(self.library.items[decision]["speaker"], "user")
