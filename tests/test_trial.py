from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram.store import Store
from engram.trial import main, summarize


class TrialTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "engram.sqlite")
        self.addCleanup(self.store.close)
        self.store.set("trial_started", "2026-06-01")
        self.stop = datetime(2026, 6, 8, tzinfo=timezone.utc)

    def capture(self, name, body):
        rid = self.store.capture(name, body)
        with self.store.db:
            self.store.db.execute("UPDATE revisions SET captured=? WHERE id=?",
                                  ("2026-06-02T12:00:00+00:00", rid))
        return rid

    def event(self, action, data, actor="user", stamp="2026-06-02T12:01:00+00:00"):
        with self.store.db:
            return self.store.db.execute("INSERT INTO events(at,actor,action,data) VALUES (?,?,?,?)",
                                         (stamp, actor, action, json.dumps(data))).lastrowid

    def test_aggregates_capture_reviews_automation_and_skipped_ids(self):
        accepted = self.capture("personal-name.md", "Private plan for next year")
        skipped = self.capture("private-diary.md", "Personal archive entry")
        pending = self.capture("pending.md", "An independent pending note")
        self.capture("credential.md", "password: synthetic-example")
        proposal = dict(revision_id=accepted, quote="Private plan", kind="goal", action="create",
                        project_id=None)
        self.event("Propose", dict(processed={accepted: True, skipped: True}, proposals={"a": proposal}),
                   actor="test-model")
        reviewed = self.event("Accept edit", dict(proposals={"a": None}))
        self.event("Propose", dict(proposals={"b": proposal}), actor="test-model")
        self.event("Dismiss", dict(proposals={"b": None}))
        auto = self.event("Auto update", {"effect": {"before": {"state": "open"}, "after": {"state": "done"}}},
                          actor="automation")
        self.event("Undo automatic change", dict(reversal=auto))
        with self.store.db:
            self.store.db.executemany("UPDATE ai_jobs SET state='complete' WHERE revision_id=?", [(accepted,), (skipped,)])
            self.store.db.execute("INSERT INTO automation_reviews VALUES (?, 'memory_create', 0)", (reviewed,))
        self.store.set("trial_review_seconds", [["2026-06-01T12:00:00+00:00", 8],
                                                ["2026-06-04T00:00:00+00:00", 16],
                                                ["2026-05-31T12:00:00+00:00", 99]])
        report = summarize(self.store, now=self.stop)
        self.assertTrue(report["seven_days_observed"])
        self.assertEqual(report["exposure"]["captures"], 4)
        self.assertEqual(report["exposure"]["eligible_inputs"], 3)
        self.assertEqual(report["queue"]["capture_to_classification_seconds"], dict(count=2, median=60, p95=60))
        self.assertEqual(report["review"]["accepted_with_edits"], 1)
        self.assertEqual(report["review"]["rejected"], 1)
        self.assertEqual(report["review"]["repeated_review_signatures"], 1)
        self.assertEqual(report["review"]["seconds"], dict(count=2, median=12, p95=16))
        self.assertEqual(report["automation"]["memory_close"]["applied"], 1)
        self.assertEqual(report["automation"]["memory_close"]["undone"], 1)
        self.assertEqual(report["automation"]["memory_create"]["incorrect"], 1)
        self.assertEqual(report["skipped_audit"]["revision_ids"], [skipped])
        serialized = json.dumps(report)
        for text in (pending, accepted, "Private plan", "personal-name.md", "synthetic-example"):
            self.assertNotIn(text, serialized)

    def test_report_cli_is_read_only_and_validates_interval(self):
        arguments = ["engram.trial", str(self.store.path), "--until", "2026-06-08"]
        before = self.store.path.read_bytes()
        out = StringIO()
        with patch("sys.argv", arguments), redirect_stdout(out):
            main()
        self.assertTrue(json.loads(out.getvalue())["seven_days_observed"])
        self.assertEqual(self.store.path.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "up to seven days"):
            summarize(self.store, since="2026-05-01", until="2026-06-07", now=self.stop)
        with closing(Store.reader(self.store.path)) as reader:
            self.assertEqual(summarize(reader, now=self.stop, sample_size=0)["skipped_audit"]["revision_ids"], [])
