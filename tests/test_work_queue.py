from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engram.store import Store
from engram.work_queue import CONTEXT, POLICY_VERSION, StaleClaim, WorkQueue


class WorkQueueTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "library.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.queue = WorkQueue(self.store)

    def _enqueue(self, name, body):
        rid = self.store.capture(name, body)
        with self.store.db:
            self.store.db.execute(
                "INSERT INTO ai_jobs(revision_id,operation,policy,state) VALUES (?,?,?,'pending')",
                (rid, CONTEXT, POLICY_VERSION),
            )
        return rid

    def test_context_claim_recovery_and_stale_guard(self):
        rid = self._enqueue("first.md", "A follow-up turn.")
        before = self.queue.claim_context()
        self.assertEqual(before.revision_id, rid)
        with closing(Store(self.path)) as restarted:
            work = WorkQueue(restarted)
            work.recover()
            after = work.claim_context()
            self.assertEqual(after.revision_id, rid)
            self.assertNotEqual(before.token, after.token)
            with self.assertRaises(StaleClaim), restarted.db:
                work.complete(restarted.db, before)
            with restarted.db:
                work.complete(restarted.db, after)
            self.assertIsNone(work.claim_context())
        self.assertEqual(self.queue.context_totals()["complete"], 1)

    def test_failure_does_not_block_next_job_and_retry_requeues(self):
        bad = self._enqueue("invalid.md", "First turn.")
        good = self._enqueue("valid.md", "Second turn.")
        first = self.queue.claim_context()
        self.assertEqual(first.revision_id, good)
        self.queue.fail(first, "Invalid output")
        second = self.queue.claim_context()
        self.assertEqual(second.revision_id, bad)
        self.assertEqual(tuple(self.queue.failures()[0]), (good, "valid.md", "Invalid output", CONTEXT))
        self.assertEqual(self.queue.retry(good), 1)
        self.assertEqual(self.queue.claim_context().revision_id, good)

    def test_backend_outages_do_not_exhaust_limited_retries(self):
        self._enqueue("a.md", "A turn waiting for Ollama.")
        for _ in range(4):
            self.queue.defer(self.queue.claim_context(), "Backend unavailable")
        self.assertEqual(self.queue.context_totals()["pending"], 1)
        for _ in range(3):
            self.queue.defer(self.queue.claim_context(), "Read interrupted", temporary_failure=True)
        self.assertEqual(self.queue.context_totals()["failed"], 1)


if __name__ == "__main__":
    unittest.main()
