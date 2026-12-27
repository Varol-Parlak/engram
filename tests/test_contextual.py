from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram import answer_model, contextual, fusion, intelligence, local_model
from engram.library import Library
from engram.query_planner import Plan
from engram.store import Store
from engram.vectors import VectorIndex


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "engram.sqlite"
        self.store = self.enterContext(closing(Store(self.path)))
        self.chat = self.enterContext(patch.object(local_model, "chat", return_value={
            "description": "Enthusiasm for weaving"}))
        self.embed = self.enterContext(patch.object(local_model, "embed", return_value=[[1., 0.]]))
        self.subject = self.turn(1, "", "Try weaving?")
        self.sibling = self.turn(2, "1", "Maybe pottery.")
        self.reply = self.turn(3, "1", "I love it.")

    def turn(self, n, parent, text):
        return self.store.capture(f"messages://conversation/a#turn-{n}", text, thread=("a", str(n), parent),
                                  written=f"2025-05-0{n}", speaker="assistant" if n == 1 else "user")

    def hits(self, **scope):
        with closing(Store.reader(self.path)) as reader:
            evidence = fusion.Evidence(Library(reader), Plan(("hobby",), **scope))
            return list(evidence.ranked(evidence.vectors(lambda: True), 900))

    def test_subject_and_original_reply_only(self):
        self.assertFalse(self.hits())
        self.assertTrue(contextual.generate(self.path, self.reply))
        self.assertNotIn("pottery", self.chat.call_args.args[2])
        rows = self.hits()
        self.assertEqual([r["revision_id"] for r in rows], [self.reply, self.subject])
        self.assertNotIn("Enthusiasm", str(rows))
        self.assertFalse(self.hits(since="2025-05-02"))
        self.assertFalse(self.hits(until="2025-05-02"))
        claim = dict(kind="fact", text="You love weaving.", citations=[
            dict(source=i, quote=r["text"]) for i, r in enumerate(rows, 1)])
        rows[0]["paired_revision_id"] = self.subject
        draft = dict(claim, citations=claim["citations"][:1])
        self.chat.side_effect = [{"claims": [draft]}, dict(keep=[1], missing="", difference=False)]
        self.assertEqual(answer_model.answer("What do I enjoy?", rows, [], verify=True), [claim])
        self.store.forget_span(self.subject, 0, 3)
        self.assertFalse(self.hits())

    def test_ambiguous_initial_and_standalone(self):
        for rid in (self.subject, self.store.capture("plain", "Hello"),
                    self.store.capture("git://abc", "Changed.", speaker="reference")):
            self.assertFalse(contextual.generate(self.path, rid))
        self.chat.assert_not_called()
        self.chat.return_value = {"description": ""}
        self.assertFalse(contextual.generate(self.path, self.reply))
        self.embed.assert_not_called()

    def test_queue_restart_resumes_without_repeating_completed_turns(self):
        from engram.work_queue import WorkQueue
        queue = WorkQueue(self.store)
        queue.enroll_contexts()
        done = queue.claim_context()
        self.assertTrue(contextual.generate(self.path, done.revision_id))
        with self.store.db:
            queue.complete(self.store.db, done)
        running = queue.claim_context()
        self.assertIsNotNone(running)
        with closing(Store(self.path)) as reopened:
            resumed = WorkQueue(reopened)
            resumed.recover()
            resumed.enroll_contexts()
            self.assertEqual(resumed.context_totals()["complete"], 1)
            self.assertEqual(resumed.claim_context().revision_id, running.revision_id)
            self.assertFalse(resumed.is_current(running))
        self.assertTrue(self.hits())

    def test_stale_work_never_embeds(self):
        def change(*args, **kwargs):
            self.turn(1, "", "Try painting?")
            return {"description": "Weaving"}
        self.chat.side_effect = change
        with self.assertRaises(ValueError):
            contextual.generate(self.path, self.reply)
        self.embed.assert_not_called()

    def test_selective_invalidation(self):
        contextual.generate(self.path, self.sibling)
        contextual.generate(self.path, self.reply)
        self.turn(2, "1", "Now painting.")
        intelligence.prune_excluded(self.store)
        with closing(VectorIndex(intelligence.vector_path(self.store))) as index:
            self.assertEqual(index.db.execute("SELECT target FROM contexts").fetchall(), [(self.reply,)])
