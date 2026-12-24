"""Schedule short local AI jobs while keeping all Tk and library writes on the UI thread."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field
import sqlite3
from threading import Event
from time import monotonic

from . import classifier, intelligence as ai, local_model, observations, preferences, questions, windows
from .local_model import ModelError, ModelUnavailable
from .model_settings import Settings
from .store import Store
from .work_queue import PREFERENCES, Claim, StaleClaim, WorkQueue


@dataclass
class Backend:
    label: str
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


class LocalJobs:
    def __init__(self, app, enabled):
        self.app = app
        self.enabled = enabled
        self.queue = WorkQueue(app.store)
        self.queue.recover()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.path = ai.vector_path(app.store)
        self.future = self.query = self.timer = None
        self.dirty = True
        self.pending = False
        self.retry_vectors = False
        self.epoch = 0
        self.privacy = app.store.ai_epoch()
        self.catalog = {}
        self.generation = Backend("Generation")
        self.embedding = Backend("Embeddings")
        self.question_request = None
        self.cancelled = Event()
        self.continuation = None
        self.index_turn = False
        self.interactive_streak = 0
        self.next_queue_check = 0
        if enabled:
            self.timer = app.root.after(200, self.tick)

    def invalidate(self, *, reset=False, capture=False):
        self.dirty = True
        self.next_queue_check = 0
        if capture:
            return
        self.epoch += 1
        if self.future and self.work[0] == "suggest":
            self.work[1].cancelled.set()
        if self.continuation:
            self._defer(self.continuation.claim)
            self.continuation = None
        if reset:
            self.cancel_question()
            self.query = None
            self.pending = False
            self.catalog = {}
            self.generation.ready("Waiting")
            self.embedding.ready("Waiting")
            self.queue.recover()
            self.app.index_progress.configure(value=0)

    def reindex(self):
        self.retry_vectors = self.dirty = True
        self.embedding.ready("Queued")
        self.status("Nomic · Embeddings queued")

    def retry(self, revision_id=None, operation=None):
        self.queue.retry(revision_id, operation)
        self.generation.ready("Queued")
        self.next_queue_check = 0
        self.app.status.refresh_ai()

    def model_changed(self):
        self.invalidate()
        self.generation.ready()
        self.queue.retry()
        if self.question_request or (self.future and self.work[0] == "question"):
            self.cancel_question()
            self.app.ask.receive(questions.result("The generation model changed. Submit the question again."))

    def status(self, text):
        self.app.ai_status.config(text=text)

    def ask(self, rid):
        store = self.app.store
        if not store.ai_available() or not store.ai_body(rid).strip() or not self.queue.request(rid):
            self.app.notice("Choose an eligible saved user or assistant passage and check AI access in Status.")
            return
        self.next_queue_check = 0
        self.app.notice("Local suggestion queued for review")
        self.app.status.refresh_ai()

    def cancel_question(self):
        self.cancelled.set()
        self.question_request = None

    def question(self, question, project=None, since="", until="", history=()):
        self.cancel_question()
        store = self.app.store
        self.cancelled = Event()
        self.question_request = (store.ai_epoch(),
                                 (store.path, question, project, since, until, list(history), self.cancelled))
        if not self.enabled or not store.ai_available():
            self.app.root.after_idle(self._offline_question)

    def _offline_question(self):
        if self.question_request:
            self.question_request = None
            message = ("Review restored privacy settings in Status before using local AI."
                       if self.enabled else "Local AI is disabled in this session.")
            self.app.ask.receive(questions.result(message))

    def submit(self, job, context, fn, *args):
        store = self.app.store
        self.work = job, context, (self.epoch, store.ai_epoch(), Settings.from_store(store))
        self.future = self.pool.submit(fn, *args)

    def tick(self):
        try:
            self.app.model_controls.poll()
            self._poll()
        finally:
            self.timer = self.app.root.after(180 if self.future else 450, self.tick)

    def _poll(self):
        privacy = self.app.store.ai_epoch()
        if self.privacy != privacy:
            self.privacy = privacy
            self.invalidate()
        if self.future:
            if not self.future.done():
                return
            future, self.future = self.future, None
            self._finish_future(future)
            self.app.status.refresh_ai()
        app = self.app
        if not app.store.ai_available():
            self._offline_question()
            return
        if app.importing:
            return
        interactive = self.question_request or self.query is not None
        if (not interactive or self.interactive_streak >= 3) and self._background():
            self.interactive_streak = 0
            return
        if self.question_request:
            privacy, args = self.question_request
            self.question_request = None
            if privacy == app.store.ai_epoch():
                self.submit("question", self.cancelled, questions.respond, *args)
                self.interactive_streak += 1
            elif not self.cancelled.is_set():
                app.ask.receive(questions.result("Library permissions changed. Submit the question again."))
        elif self.query is not None:
            query, self.query = self.query, None
            if self.embedding.available():
                self.submit("search", query, ai.lookup, self.path, query, app.store.path, privacy)
                self.interactive_streak += 1

    def _background(self):
        app = self.app
        manual_only = app.store.get("background_ai_paused", False)
        can_index = not manual_only and self.embedding.available() and (self.dirty or self.pending)
        on_ac = None
        if can_index or (not manual_only and self.generation.available()):
            on_ac = not (windows.on_battery() or windows.heavy_load())
        can_index = can_index and (on_ac or self.retry_vectors)
        if can_index and self.index_turn:
            self._index()
            return True
        if self.generation.available() and self._start_classification(manual_only or not on_ac):
            self.index_turn = True
            return True
        if can_index:
            self._index()
            return True
        if self.dirty and not manual_only and not on_ac and self.embedding.available():
            self.status("Indexing waits for AC power and lower load")
        return False

    def _index(self):
        app, embedding = self.app, self.embedding
        embedding.state = "Indexing"
        self.status("Nomic · Indexing locally…")
        if self.dirty:
            self.catalog = {key: body for key, _, _, body in ai.cards(app.library)}
        privacy = app.store.ai_epoch()
        self.submit("index", None, ai.index_batch, app.store.path, self.path, self.catalog,
                    self.dirty, self.retry_vectors, 16, privacy)
        self.retry_vectors = self.dirty = self.index_turn = False

    def _start_classification(self, manual_only):
        app = self.app
        work = self.continuation
        if work:
            self.continuation = None
            if not self.queue.is_current(work.claim):
                work = None
            elif manual_only and not work.claim.manual:
                self._defer(work.claim)
                work = None
        if not work:
            if monotonic() < self.next_queue_check:
                return False
            claim = self.queue.claim(manual_only=manual_only)
            if not claim:
                self.next_queue_check = monotonic() + 2
                return False
            settings = Settings.from_store(app.store)
            try:
                source = app.store.db.execute("SELECT speaker FROM revisions WHERE id=?", (claim.revision_id,)).fetchone()
                if source and source[0] == "reference" and not observations.current_reference(app.store, claim.revision_id):
                    prompt = None
                elif claim.operation == PREFERENCES:
                    prompt = preferences.prompt(app.library, claim.revision_id, settings)
                else:
                    prompt = app.library.prompt(claim.revision_id, settings=settings)
                if not prompt or not prompt[1]["windows"]:
                    with app.store.db:
                        self.queue.complete(app.store.db, claim)
                    app.status.refresh_ai()
                    return True
            except (ModelError, ValueError, TypeError, KeyError, OSError, sqlite3.Error) as exc:
                self._classification_failed(claim, exc)
                app.status.refresh_ai()
                return True
            work = Classification(claim, prompt[1], settings)
        phase = "Checking everyday preferences" if work.claim.operation == PREFERENCES else "Classifying"
        self.generation.state = f"{work.settings.model} · {phase}"
        context = dict(work.context, windows=[work.context["windows"][work.index]])
        self.submit("suggest", work, classify, app.store.path, app.store.ai_epoch(), context, work.settings,
                    work.claim, work.cancelled)
        app.status.refresh_ai()
        return True

    def _finish_future(self, future):
        app = self.app
        job, context, (epoch, privacy, settings) = self.work
        store = app.store
        stale = privacy != store.ai_epoch() or not store.ai_available()
        if job == "suggest":
            stale = (stale or epoch != self.epoch or settings != Settings.from_store(store)
                     or not self.queue.is_current(context.claim)
                     or (not context.claim.manual and store.get("background_ai_paused", False)))
        elif job == "question":
            stale = stale or context.is_set() or settings != Settings.from_store(store)
        elif job == "index":
            stale = stale or epoch != self.epoch
        if stale:
            if job == "suggest":
                self._defer(context.claim)
                self.generation.ready()
            elif job == "question" and not context.is_set():
                app.ask.receive(questions.result("Local AI settings changed. Submit the question again."))
            return
        try:
            self.finished(job, context, future.result())
        except (ModelError, ValueError, TypeError, KeyError, OSError, sqlite3.Error) as exc:
            if job == "question":
                app.ask.receive(questions.result("The local library could not answer this question."))
            elif job == "suggest":
                self._classification_failed(context.claim, exc)
            elif job in {"index", "search"}:
                if job == "index":
                    self.dirty = True
                state = ("Unavailable · Waiting for Ollama" if isinstance(exc, ModelUnavailable)
                         else "Index interrupted · Retry in Status")
                self.embedding.failed(state)
                self.status(f"Nomic · {state}")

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
        self.app.notice("Classification interrupted. Check Status for details.")

    def finished(self, job, context, result):
        app = self.app
        if job == "question":
            app.ask.receive(result)
            if result.get("generation_available") is False:
                self.generation.failed()
            if model := result.get("generation_model"):
                if result.get("generation_available") is not False:
                    self.generation.ready()

                def warn():
                    if not context.is_set():
                        app.ask.status.set(f"{app.ask.status.get()} {model} is using CPU for generation.")

                app.model_controls.check(model, after_inference=True, on_cpu=warn)
        elif job == "search":
            self.embedding.ready()
            if app.find.query.get().strip() == context:
                app.find.refresh(semantic=result)
        elif job == "index":
            self.pending = bool(result["pending"])
            self.embedding.ready(f"{result['indexed']}/{result['total']} passages indexed"
                                 + (f" · {result['failed']} need retry" if result["failed"] else ""))
            app.index_progress.configure(maximum=max(1, result["total"]), value=result["indexed"])
            self.status(f"Nomic · {self.embedding.state}")
            if app.find.query.get().strip() and not self.dirty and not self.pending:
                app.find.request_semantic()
        elif job == "suggest":
            context.proposals.extend(result)
            context.index += 1
            self.generation.ready()
            if context.index < len(context.context["windows"]):
                self.continuation = context
                return
            model = context.settings.model
            claim = context.claim
            before = len(app.library.events)
            count = app.library.queue_local(claim.revision_id, context.proposals, model=model,
                                            context=context.context,
                                            review_only=bool(claim.rescan_id or claim.manual
                                                             or claim.operation == PREFERENCES),
                                            completion=lambda db: self.queue.complete(db, claim))
            app.model_controls.check(model, after_inference=True)
            if len(app.library.events) != before:
                app.changed()
            if claim.manual and count:
                app.book.select(app.review)
            app.notice(f"{model} · {count} new suggestions awaiting review")

    def close(self):
        self.cancel_question()
        if self.future and self.work[0] == "suggest":
            self.work[1].cancelled.set()
        if self.timer:
            self.app.root.after_cancel(self.timer)
        if self.continuation:
            self._defer(self.continuation.claim)
        self.pool.shutdown(wait=False, cancel_futures=True)
