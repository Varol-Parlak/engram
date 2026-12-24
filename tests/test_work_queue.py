import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engram.library import Library
from engram.store import Store
from engram.work_queue import StaleClaim, WorkQueue


class WorkQueueTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "library.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.queue = WorkQueue(self.store)

    def test_capture_is_durable_and_interrupted_claim_can_run_once(self):
        rid = self.store.capture("first.md", "A durable fact about this project.")
        before = self.queue.claim()
        self.assertEqual(before.revision_id, rid)
        with closing(Store(self.path)) as restarted:
            work = WorkQueue(restarted)
            work.recover()
            after = work.claim()
            self.assertEqual(after.revision_id, rid)
            self.assertNotEqual(before.token, after.token)
            with self.assertRaises(StaleClaim), restarted.db:
                work.complete(restarted.db, before)
            with restarted.db:
                work.complete(restarted.db, after)
            self.assertIsNone(work.claim())
        self.assertEqual(self.queue.totals()["complete"], 1)

    def test_open_failure_does_not_block_next_revision(self):
        bad = self.store.capture("invalid.md", "An input with an invalid model result.")
        good = self.store.capture("valid.md", "An independent note to process.")
        first = self.queue.claim()
        self.queue.fail(first, "Invalid model output")
        self.assertEqual(self.queue.claim().revision_id, good)
        self.assertEqual(tuple(self.queue.failures()[0]), (bad, "invalid.md", "Invalid model output", "classify"))
        self.assertEqual(self.queue.retry(bad), 1)
        self.assertEqual(self.queue.claim().revision_id, bad)

    def test_backend_outages_do_not_exhaust_limited_per_input_retries(self):
        self.store.capture("a.md", "A local model takes a while to come online.")
        for _ in range(4):
            self.queue.defer(self.queue.claim(), "Backend unavailable")
        self.assertEqual(self.queue.totals()["pending"], 1)
        for _ in range(3):
            self.queue.defer(self.queue.claim(), "Read interrupted", temporary_failure=True)
        self.assertEqual(self.queue.totals()["failed"], 1)

    def test_valid_empty_commits_with_completion_and_rolls_back_if_event_fails(self):
        rid = self.store.capture("empty.md", "A routine line with no lasting information.")
        claim = self.queue.claim()
        library = Library(self.store)
        self.store.db.execute("""CREATE TRIGGER test_reject_proposal BEFORE INSERT ON events
           BEGIN SELECT RAISE(ABORT,'test write interruption'); END""")

        def completion(db):
            self.queue.complete(db, claim)

        with self.assertRaises(sqlite3.IntegrityError):
            library.queue_local(rid, [], completion=completion)
        self.assertTrue(self.queue.is_current(claim))
        self.store.db.execute("DROP TRIGGER test_reject_proposal")
        self.assertEqual(library.queue_local(rid, [], completion=completion), 0)
        self.assertEqual(self.queue.totals()["complete"], 1)
        self.assertIsNone(self.queue.claim())

    def test_historical_preview_respects_privacy_and_invalidates_paused_inference(self):
        old = self.store.capture("older.md", "An eligible note.", written="2024-01-01")
        hidden_text = "A withdrawn statement unique to its source."
        hidden = self.store.capture("hidden.md", hidden_text, written="2024-01-02")
        later = self.store.capture("later.md", "Another eligible note.", written="2025-01-01")
        with self.store.db:
            self.store.db.execute("DELETE FROM ai_jobs")
        self.store.forget_span(hidden, 0, len(hidden_text))
        selected, sample, counts = self.queue.historical(Library(self.store), until="2024-12-31")
        self.assertEqual(selected, [old])
        self.assertEqual(sample, ["An eligible note."])
        self.assertEqual(dict(counts), {"matched": 2, "excluded": 1, "eligible": 1})
        scan = self.queue.start_rescan([old, later])
        first = self.queue.claim()
        self.queue.control_rescan(scan, "paused")
        self.assertIsNone(self.queue.claim())
        with self.assertRaises(StaleClaim), self.store.db:
            self.queue.complete(self.store.db, first)
        self.queue.control_rescan(scan, "active")
        with self.store.db:
            self.queue.complete(self.store.db, self.queue.claim())
        self.queue.control_rescan(scan, "cancelled")
        self.assertIsNone(self.queue.claim())
        record, totals = self.queue.rescan_status()
        self.assertEqual(record[1], "cancelled")
        self.assertEqual(totals, {"cancelled": 1, "complete": 1})


if __name__ == "__main__":
    unittest.main()
