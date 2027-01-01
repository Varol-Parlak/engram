"""Schedule local embedding and idle contextual-indexing work for the desktop service."""

from contextlib import closing
from dataclasses import dataclass, field
import sqlite3
from threading import Event
from time import monotonic

from . import contextual, intelligence as ai, local_model, windows
from .local_model import ModelUnavailable
from .store import Store, digest
from .work_queue import Claim, WorkQueue


@dataclass
class Backend:
    state: str = "Waiting"
    due: float = 0
    outages: int = 0

    def available(self):
        return monotonic() >= self.due

    def failed(self, state="Unavailable · Waiting for Ollama"):
        self.state = state
        self.outages += 1
        self.due = monotonic() + min(60, 2 ** min(self.outages, 6))

    def ready(self, state="Available"):
        self.state = state
        self.due = self.outages = 0


@dataclass
class IndexBatch:
    reconcile: bool
    retry: bool
    epoch: tuple
    cancelled: Event = field(default_factory=Event)


@dataclass
class ContextWork:
    claim: Claim
    epoch: tuple
    cancelled: Event = field(default_factory=Event)


def _format_eta(seconds: float) -> str:
    if seconds < 60:
        return f"{max(1, round(seconds))}s"
    if seconds < 3600:
        return f"{round(seconds / 60)}m"
    hours, rem = divmod(round(seconds / 60), 60)
    return f"{hours}h {rem}m" if rem else f"{hours}h"


def _idle():
    return windows.idle() and not windows.on_battery() and not windows.heavy_load()


class LocalJobs:
    """One background inference at a time. Only the DB thread claims and commits work."""

    def __init__(self, service):
        self.app = service
        self.queue = service.queue
        self.dirty = True
        self.pending = self.retry_vectors = False
        self.generation = Backend()
        self.embedding = Backend()
        self.active = None
        self.context_cursor = None
        self.next_context = 0
        self.index_stats = None
        self._index_rate = None

    def interrupt_context(self):
        if isinstance(self.active, ContextWork):
            self.active.cancelled.set()

    def invalidate(self, *, reset=False, capture=False):
        self.dirty = True
        self.context_cursor = None
        self.interrupt_context()
        if capture:
            return
        if self.active:
            self.active.cancelled.set()
        if reset:
            self.pending = self.retry_vectors = False
            self.generation.ready("Waiting")
            self.embedding.ready("Waiting")
            self.app.index_progress = 0
            self.index_stats = None
            self._index_rate = None
            self.app.index_stats = None
            if self.app.local_ai:
                self.app.ai_status = f"{local_model.embed_label()} · Waiting for local index"

    def reindex(self):
        self.retry_vectors = self.dirty = True
        self._index_rate = None
        self.embedding.ready("Queued")
        self.app.ai_status = f"{local_model.embed_label()} · Embeddings queued"

    def _apply_index_progress(self, stats, *, active=False):
        app = self.app
        total, indexed, pending, failed = stats["total"], stats["indexed"], stats["pending"], stats["failed"]
        self.index_stats = dict(stats)
        if pending <= 0:
            self._index_rate = None
        elif self._index_rate is None or indexed < self._index_rate[1]:
            self._index_rate = (monotonic(), indexed)
        eta = ""
        if pending > 0 and self._index_rate is not None:
            elapsed = monotonic() - self._index_rate[0]
            done_since = indexed - self._index_rate[1]
            if elapsed >= 2 and done_since >= 16:
                eta = _format_eta(pending / (done_since / elapsed))
        app.index_progress = round(indexed * 100 / total) if total else 0
        app.index_stats = {**stats, "eta": eta}
        if not total:
            state_text = "Indexing locally…" if active else "Ready"
        else:
            base = f"{indexed}/{total} passages indexed"
            if pending > 0:
                detail = f"{app.index_progress}% · {pending} left" + (f" · ~{eta}" if eta else "")
                base = f"{base} ({detail})"
            state_text = base + (f" · {failed} need retry" if failed else "")
        if active:
            self.embedding.state = state_text
        else:
            self.embedding.ready(state_text)
        app.ai_status = f"{local_model.embed_label()} · {state_text}"

    def _update_index_progress(self, work, stats):
        if self.active is work and not work.cancelled.is_set() and not self.app._stop.is_set():
            self._apply_index_progress(stats, active=True)

    def retry(self, revision_id=None, operation=None):
        self.queue.retry(revision_id, operation)
        self.generation.ready("Queued")
        self.next_context = 0

    def run(self):
        """Run separately from capture and interactive requests, even during Ollama outages."""
        app = self.app
        while not app._stop.is_set():
            try:
                if self.step():
                    continue
            except Exception as exc:
                if app._stop.is_set():
                    return
                # Report unexpected local failures without leaking evidence into the UI.
                app.notice = f"Local AI interrupted ({type(exc).__name__}). Retrying."
                if app._stop.wait(2):
                    return
            app._stop.wait(0.45)

    def step(self):
        app = self.app
        work = app._run(self._pick)
        if work is None:
            return False
        if work is True:
            return True
        try:
            if isinstance(work, ContextWork):
                with closing(Store.reader(app.db_path)) as reader:
                    def active():
                        return (not work.cancelled.is_set() and not app._stop.is_set() and not app.importing
                                and not app._ai_readers and not self.dirty and _idle()
                                and reader.ai_epoch() == work.epoch and WorkQueue(reader).is_current(work.claim)
                                and not reader.get("background_ai_paused", False))
                    result = contextual.generate(app.db_path, work.claim.revision_id, active=active)
            else:
                def progress(stats):
                    if not work.cancelled.is_set() and not app._stop.is_set():
                        app._run(lambda: self._update_index_progress(work, stats))

                result = ai.index_batch(app.db_path, app.vec_path, work.reconcile,
                                        work.retry, 64, work.epoch, cancelled=work.cancelled,
                                        calibrate=True, on_progress=progress)
        except Exception as exc:
            result = exc
        if not app._stop.is_set():
            app._run(lambda: self._finish(work, result))
        return True

    def _pick(self):
        app = self.app
        if (not app.local_ai or app._stop.is_set() or app.importing
                or not app.store.ai_available() or self.active):
            return None
        paused = app.store.get("background_ai_paused", False)
        can_index = not paused and self.embedding.available() and (self.dirty or self.pending)
        can_context = (not paused and not app._ai_readers and self.generation.available()
                       and self.embedding.available() and monotonic() >= self.next_context)
        if not (can_index or can_context):
            return None
        if (can_index and not self.retry_vectors
                and (windows.on_battery(below=20) or windows.heavy_load(memory_limit=95))):
            app.ai_status = "Indexing paused for low battery or high load"
            can_index = False
        if can_index:
            was_dirty = self.dirty
            self.active = IndexBatch(self.dirty, self.retry_vectors, app.store.ai_epoch())
            self.retry_vectors = self.dirty = False
            if self.index_stats and self.index_stats.get("pending", 0) > 0 and not was_dirty:
                self._apply_index_progress(self.index_stats, active=True)
            else:
                self.embedding.state = "Indexing"
                app.ai_status = f"{local_model.embed_label()} · Indexing locally…"
            return self.active

        if can_context and not (self.dirty or self.pending) and _idle():
            # At most one model job per idle interval. Discover older pages
            # incrementally, keeping newly captured turns at the front.
            self.next_context = monotonic() + 2
            if self.context_cursor != 0:
                self.context_cursor = self.queue.enroll_contexts(self.context_cursor)
            claim = self.queue.claim_context()
            if claim:
                self.active = ContextWork(claim, app.store.ai_epoch())
                self.generation.state = "Adding conversation context"
                return self.active
        elif paused:
            self.generation.state = "Background paused"
        elif not self.dirty and not self.pending and not _idle():
            self.generation.state = "Waiting for idle AC power"

    def _finish(self, work, result):
        app = self.app
        store = app.store
        self.active = None
        stale = work.cancelled.is_set() or app._stop.is_set() or not store.ai_available()
        paused = store.get("background_ai_paused", False)
        if isinstance(work, ContextWork):
            claim = work.claim
            self.generation.ready()
            if not self.queue.is_current(claim):
                return
            if stale or paused or work.epoch != store.ai_epoch() or isinstance(result, ValueError):
                self._defer(claim)
            elif isinstance(result, Exception):
                unavailable = isinstance(result, ModelUnavailable)
                self.queue.defer(claim, "Context unavailable", 30, temporary_failure=not unavailable)
                if unavailable:
                    self.generation.failed()
            else:
                with store.db:
                    # Remember the input version of unresolved turns, without storing their text.
                    reason = "" if result else digest(contextual.provenance(contextual.inputs(store, claim.revision_id)))
                    self.queue.complete(store.db, claim, reason)
            return

        if stale or paused or work.epoch != store.ai_epoch():
            self.dirty = True
            if not self.retry_vectors:
                label = local_model.embed_label()
                app.ai_status = f"{label} · Indexing paused" if paused else f"{label} · Waiting for local index"
            return
        if isinstance(result, Exception):
            if isinstance(result, ModelUnavailable):
                # Embedding runs after reconciliation. Retry from the sidecar
                # queue instead of rereading every archived turn during an outage.
                self.pending = True
                self.embedding.failed()
            else:
                self.dirty = True
                self.embedding.failed("Index interrupted · Retry in Status")
            app.ai_status = f"{local_model.embed_label()} · {self.embedding.state}"
        else:
            self.pending = bool(result["pending"])
            if not self.dirty and not self.pending:
                app.index_revision += 1
            self._apply_index_progress(result, active=False)

    def _defer(self, claim, *args, **kwargs):
        if self.queue.is_current(claim):
            self.queue.defer(claim, *args, **kwargs)
