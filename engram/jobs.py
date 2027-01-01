"""Schedule local classification and embedding work for the desktop service."""

from contextlib import closing
from dataclasses import dataclass, field
import sqlite3
from threading import Event
from time import monotonic

from . import classifier, contextual, intelligence as ai, local_model, observations, policy, preferences, windows
from .local_model import ModelError, ModelUnavailable
from .model_settings import Settings
from .store import Store, digest
from .work_queue import PREFERENCES, Claim, StaleClaim, WorkQueue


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
class Classification:
    claim: Claim
    context: dict
    settings: Settings
    index: int = 0
    proposals: list = field(default_factory=list)
    cancelled: Event = field(default_factory=Event)


def classify(database, privacy, context, settings, claim, cancelled):
    # A worker may start after privacy or library settings have changed.
    def current():
        if cancelled.is_set():
            return False
        with closing(Store.reader(database)) as store:
            return (not cancelled.is_set() and store.ai_available() and store.ai_epoch() == privacy
                    and Settings.from_store(store) == settings and WorkQueue(store).is_current(claim)
                    and (claim.manual or not store.get("background_ai_paused", False)))

    if not current():
        raise StaleClaim("Classification permissions changed")
    with local_model.request_guard(current):
        suggest = preferences.suggest if claim.operation == PREFERENCES else classifier.suggest
        return suggest(context, settings)


@dataclass
class IndexBatch:
    catalog: dict
    reconcile: bool
    retry: bool
    epoch: tuple
    added_cards: tuple = ()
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
        self.catalog = {}
        self.added_cards = set()
        self.generation = Backend()
        self.embedding = Backend()
        self.continuation = self.active = None
        self.next_queue_check = 0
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
        self.added_cards.clear()
        self.next_queue_check = 0
        if capture:
            return
        if self.active:
            self.active.cancelled.set()
            if isinstance(self.active, Classification):
                self._defer(self.active.claim)
        if self.continuation:
            self._defer(self.continuation.claim)
            self.continuation = None
        if reset:
            self.pending = self.retry_vectors = False
            self.app.manual_review = None
            self.catalog = {}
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
        self.next_queue_check = 0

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
        if work is True:  # An ineligible or invalid record was handled without inference.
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
            elif isinstance(work, IndexBatch):
                def progress(stats):
                    if not work.cancelled.is_set() and not app._stop.is_set():
                        app._run(lambda: self._update_index_progress(work, stats))

                result = ai.index_batch(app.db_path, app.vec_path, work.catalog, work.reconcile,
                                        work.retry, 64, work.epoch, cancelled=work.cancelled,
                                        added_cards=work.added_cards, calibrate=True, on_progress=progress)
            else:
                context = dict(work.context, windows=[work.context["windows"][work.index]])
                result = classify(app.db_path, context["epoch"], context, work.settings, work.claim, work.cancelled)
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
        can_index = not paused and self.embedding.available() and (self.dirty or self.pending or bool(self.added_cards))
        can_classify = self.generation.available() and (
            self.continuation is not None or monotonic() >= self.next_queue_check)
        can_context = (not paused and not app._ai_readers and self.generation.available()
                       and self.embedding.available() and monotonic() >= self.next_context)
        if not (can_index or can_classify or can_context):
            return None
        if (can_index and not self.retry_vectors
                and (windows.on_battery(below=20) or windows.heavy_load(memory_limit=95))):
            app.ai_status = "Indexing paused for low battery or high load"
            can_index = False
        # Finish pending embeddings ahead of background classification. Keep
        # manual requests responsive and preserve a suspended multi-window job.
        if can_classify and (not can_index or not self.continuation or self.continuation.claim.manual):
            manual_only = can_index or paused or windows.on_battery() or windows.heavy_load()
            work = self._classification(manual_only, indexing=can_index)
            if work:
                if isinstance(work, Classification):
                    self.active = work
                return work
        if can_index:
            if self.dirty:
                self.catalog = {key: body for key, _, _, body in ai.cards(app.library)}
            self.active = IndexBatch(self.catalog, self.dirty, self.retry_vectors, app.store.ai_epoch(),
                                     tuple(self.added_cards))
            was_dirty = self.dirty
            self.added_cards.clear()
            self.retry_vectors = self.dirty = False
            if self.index_stats and self.index_stats.get("pending", 0) > 0 and not was_dirty:
                self._apply_index_progress(self.index_stats, active=True)
            else:
                self.embedding.state = "Indexing"
                app.ai_status = f"{local_model.embed_label()} · Indexing locally…"
            return self.active

        if can_context and not (self.dirty or self.pending or self.continuation) and _idle():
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

    def _classification(self, manual_only, *, indexing=False):
        app = self.app
        work, self.continuation = self.continuation, None
        if work:
            if not self.queue.is_current(work.claim):
                work = None
            elif manual_only and not work.claim.manual:
                self._defer(work.claim)
                work = None
        if not work:
            claim = self.queue.claim(manual_only=manual_only)
            if not claim:
                if indexing:
                    return None
                self.next_queue_check = monotonic() + 2
                if app.store.get("background_ai_paused", False):
                    self.generation.state = "Background paused"
                else:
                    self.generation.state = "Waiting for AC power and lower load" if manual_only else "Ready"
                return None
            try:
                settings = Settings.from_store(app.store)
                source = app.store.db.execute("SELECT speaker FROM revisions WHERE id=?", (claim.revision_id,)).fetchone()
                if source and source[0] == "reference" and not observations.current_reference(app.store, claim.revision_id):
                    prompt = None
                elif claim.operation == PREFERENCES:
                    prompt = preferences.prompt(app.library, claim.revision_id, settings)
                else:
                    organize = not claim.manual and policy.organizing(app.library)
                    prompt = app.library.prompt(claim.revision_id, settings=settings, organize=organize)
                if not prompt or not prompt[1]["windows"]:
                    with app.store.db:
                        self.queue.complete(app.store.db, claim)
                    return True
                work = Classification(claim, prompt[1], settings)
            except Exception as exc:
                self._classification_failed(claim, exc)
                return True
        phase = "Checking everyday preferences" if work.claim.operation == PREFERENCES else "Classifying"
        self.generation.state = f"{work.settings.model} · {phase}"
        return work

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
                    self.queue._change(store.db, claim, "complete", reason)
            return
        if isinstance(work, IndexBatch):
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
            return

        claim = work.claim
        if (stale or (paused and not claim.manual) or work.context["epoch"] != store.ai_epoch()
                or work.settings != Settings.from_store(store) or not self.queue.is_current(claim)):
            self._defer(claim)
            self.generation.ready("Waiting")
            return
        try:
            if isinstance(result, Exception):
                raise result
            work.proposals.extend(result)
            work.index += 1
            self.generation.ready()
            if work.index < len(work.context["windows"]):
                self.continuation = work
                return
            before = len(app.library.events)
            organizing = policy.organizing(app.library)
            waiting = app._review_count() if organizing else 0
            count = app.library.queue_local(
                claim.revision_id, work.proposals, model=work.settings.model, context=work.context,
                review_only=bool((claim.rescan_id and not organizing) or claim.manual or claim.operation == PREFERENCES),
                completion=lambda db: self.queue.complete(db, claim))
        except Exception as exc:
            self._classification_failed(claim, exc)
            return
        app._schedule_model_check(work.settings.model)
        # Proposals are review-only data. Rebuild generated pages and vectors when
        # automation also accepted a change, not for every sentence in an import.
        changes = app.library.events[before + 1:]
        if organizing:
            count = app._review_count() - waiting
        if changes and organizing:
            # Filing only adds cards or attaches evidence. Neither operation changes
            # the original transcript or requires rereading every source.
            if not self.dirty:
                created = {event["data"]["effect"]["item_id"] for event in changes
                           if event["data"]["effect"]["created"]}
                for key, _, _, body in ai.cards(app.library, item_ids=created):
                    self.catalog[key] = body
                    self.added_cards.add(key)
            app._invalidate_findings_locked()
            app._views_sync()
            app.notice = f"Auto-organized {len(changes)} · {app._review_count()} need review"
        elif changes:
            app._changed_locked()
        else:
            app.revision += 1
        if claim.manual and count:
            app.manual_review = dict(revision=app.revision, source=claim.revision_id)
        if claim.manual or count:
            app.notice = f"{work.settings.model} · {count} new suggestions awaiting review"

    def _defer(self, claim, *args, **kwargs):
        if self.queue.is_current(claim):
            self.queue.defer(claim, *args, **kwargs)

    def _classification_failed(self, claim, exc):
        if isinstance(exc, StaleClaim):
            self._defer(claim)
        elif isinstance(exc, ModelUnavailable):
            self.generation.failed()
            self._defer(claim, "Generation model unavailable.", self.generation.due - monotonic())
        elif isinstance(exc, (OSError, sqlite3.Error)):
            self._defer(claim, "Library access was interrupted.", 5 * (claim.attempts + 1), temporary_failure=True)
        elif self.queue.is_current(claim):
            self.generation.ready()
            reason = str(exc) if isinstance(exc, ModelError) else "The result could not be validated."
            self.queue.fail(claim, reason)
        self.app.notice = "Classification interrupted. Check Status for details."
