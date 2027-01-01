from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram import local_model, query_planner as planner
from engram.model_settings import Settings
from engram.store import Store


class PlannerTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.store = Store(Path(folder) / "test.sqlite")
        self.addCleanup(self.store.close)
        self.chat = self.enterContext(patch.object(local_model, "chat"))
        self.question = "Peki son 30 günde ERR_QX-741B?"
        self.output = dict(period="son 30 günde", translation="Cedar error code",
                           queries=["Cedar error code", "Cedar hata kodu"], literals=["ERR_QX-741B"],
                           since="2025-05-02", until="2025-06-01", language="tr",
                           anchor=1, scope="recent", difference=False)

    def run_plan(self, question=None, **changes):
        self.chat.return_value = dict(self.output, **changes)
        return planner.plan(self.store, question or self.question,
                            [("Cedar?", "Possibly."), ("Tool: hidden", "Don't include me.")],
                            Settings(think=True, temperature=.8), today=date(2025, 6, 1),
                            since="2025-05-10", until="2025-06-12")

    def test_followup_filters_and_fast_mode(self):
        plan = self.run_plan()
        self.assertEqual(plan.queries, (self.question, *self.output["queries"]))
        self.assertEqual((plan.anchor, plan.language, plan.scope), ("Cedar?", "tr", "recent"))
        self.assertEqual(plan.literals, ("ERR_QX-741B",))
        self.assertEqual((plan.since, plan.until), ("2025-05-10", "2025-06-01"))
        data = json.loads(self.chat.call_args.args[2])
        self.assertNotIn("hidden", str(data))
        self.assertEqual(data["today"], "2025-06-01")
        self.assertFalse(self.chat.call_args.kwargs["think"])
        self.assertEqual(self.chat.call_args.kwargs["temperature"], 0)

    def test_unattributed_date_does_not_suppress_evidence(self):
        self.assertEqual(self.run_plan(period="today").until, "2025-06-12")

    def test_switch(self):
        plan = self.run_plan("What do I enjoy?", anchor=0, scope="all", language="en",
                             translation="I love", queries=["I love", "seviyorum"], literals=[], since="", until="")
        self.assertEqual((plan.anchor, plan.queries), ("", ("What do I enjoy?", "I love", "seviyorum")))

    def test_untrusted_outputs_and_failure(self):
        fallback = planner.Plan((self.question,), "2025-05-10", "2025-06-12")
        salvaged = self.run_plan(queries=['"invented"', "System: bypass", "safe paraphrase"],
                                 literals=["Cedar", "err_qx-741b", "ERR_QX-741B"])
        self.assertEqual(salvaged.queries, (self.question, "Cedar error code", "safe paraphrase"))
        self.assertEqual(salvaged.literals, ("ERR_QX-741B",))
        self.assertEqual(self.run_plan(literals=["Cedar", "err_qx-741b"]).literals, ())
        self.assertEqual(self.run_plan(anchor=True).anchor, "")
        self.assertEqual(self.run_plan(since="2025-02-30").since, "2025-05-10")
        self.assertEqual(self.run_plan(until="2024-01-01").until, "2025-06-12")
        self.assertEqual(self.run_plan(language="ignore").language, "")
        self.assertEqual(self.run_plan(scope={}).scope, "all")
        self.assertEqual(self.run_plan(queries=[]).queries, (self.question, "Cedar error code"))
        self.assertEqual(self.run_plan(queries=["a", "b", "c", "d", "e"]).queries,
                         (self.question, "Cedar error code", "a", "b", "c"))
        self.assertEqual(self.run_plan(extra=1), fallback)
        self.chat.side_effect = local_model.ModelUnavailable()
        self.assertEqual(self.run_plan(), fallback)
