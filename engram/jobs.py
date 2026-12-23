"""One Ollama job at a time. Submit immutable inputs and update Tk only on its own thread."""
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
from threading import Event
import sqlite3

from . import intelligence as ai, windows
from .local_model import ModelError, ModelUnavailable
from .model_settings import Settings
from . import questions


class LocalJobs:
    def __init__(self, app, enabled):
        self.app = app
        self.enabled = enabled
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.path = ai.vector_path(app.store)
        self.future = self.query = self.request = self.timer = None
        self.dirty = True
        self.pending = False
        self.catalog = {}
        self.retry = False
        self.epoch = 0
        self.backoff = 0
        self.run_hints = True
        self.skipped = set()
        self.question_request = None
        self.cancelled = Event()
        if enabled:
            self.timer = app.root.after(200, self.tick)

    def invalidate(self, *, reset=False):
        self.dirty = self.run_hints = True
        if reset:
            self.pending = False
            self.catalog = {}
            self.app.index_progress.configure(value=0)
            self.cancel_question()
            self.epoch += 1
            self.request = self.query = None
            self.skipped.clear()

    def reindex(self):
        self.backoff = 0
        self.skipped.clear()
        self.retry = self.dirty = self.run_hints = True
        self.status("Embeddings queued")

    def model_changed(self):
        self.backoff = 0
        self.skipped.clear()
        self.run_hints = True

    def status(self, text):
        self.app.ai_status.config(text=text)

    def ask(self, rid):
        prompt = self.app.library.prompt(rid)
        if not prompt or not prompt[1]:
            self.app.notice("Choose a user message without a sensitive-text warning.")
            return
        self.request = prompt
        self.app.notice("Local suggestion queued for review")

    def cancel_question(self):
        self.cancelled.set()
        self.question_request = None

    def question(self, question, project=None, since="", until="", history=()):
        self.cancel_question()
        self.cancelled = Event()
        self.question_request = (self.app.store.path, question, project, since, until, list(history), self.cancelled)
        if not self.enabled:
            self.app.root.after_idle(self._offline_question)

    def _offline_question(self):
        if self.question_request:
            self.question_request = None
            self.app.ask.receive(questions.result("Local AI is disabled in this test session."))

    def submit(self, job, context, fn, *args):
        self.work = job, context, self.epoch
        self.future = self.pool.submit(fn, *args)

    def tick(self):
        try:
            self._poll()
        finally:
            self.timer = self.app.root.after(180 if self.future or self.dirty or self.pending else 400, self.tick)

    def _poll(self):
        if self.future:
            if not self.future.done():
                return
            future, self.future = self.future, None
            job, context, epoch = self.work
            if epoch == self.epoch:
                try:
                    self.finished(job, context, future.result())
                except (ModelError, ValueError, OSError, sqlite3.Error) as exc:
                    if job == "question":
                        if not context.is_set():
                            self.app.ask.receive(questions.result("The local library could not answer this question."))
                        return
                    if job == "suggest":
                        rid, _, settings = context
                        self.app.model_controls.check(settings.model, after_inference=True)
                        if settings != Settings.from_store(self.app.store):
                            self.app.notice(f"{settings.model} could not process this message.")
                            return
                        if not isinstance(exc, ModelUnavailable):
                            self.skipped.add(rid)
                            self.status(f"{settings.model} · {len(self.skipped)} messages need retry")
                            self.app.notice("Model could not process this message. It remains searchable.")
                            return
                        self.app.notice(f"{settings.model} unavailable. Check Ollama or use offline rules.")
                    if job != "search":
                        self.backoff = monotonic() + 60
                    if job == "index":
                        self.dirty = True
                    self.status("Local AI unavailable · Check Ollama or retry")
        app = self.app
        if app.importing:
            return
        if self.question_request:
            args, self.question_request = self.question_request, None
            self.submit("question", self.cancelled, questions.respond, *args)
            return
        if self.query is not None:
            q, self.query = self.query, None
            self.submit("search", q, ai.lookup, self.path, q)
            return
        if self.request:
            prompt, self.request = self.request, None
            self.start_suggest(prompt, True)
            return
        if app.store.get("paused", False):
            self.status("Local indexing paused · Resume capture to continue")
            return
        if self.backoff > monotonic():
            return
        model_hints = self.run_hints and app.hints.get() and app.model_hints.get()
        if not (self.dirty or self.pending or model_hints):
            return
        if not self.retry and (windows.on_battery() or windows.heavy_load()):
            if self.dirty or self.pending:
                self.status("Indexing waits for AC power and lower load")
            return
        if self.dirty or self.pending:
            if self.dirty:
                self.status("Nomic · Indexing locally…")
                self.catalog = {key: body for key, _, _, body in ai.cards(app.library)}
            self.submit("index", None, ai.index_batch, app.store.path, self.path, self.catalog,
                        self.dirty, self.retry)
            self.retry = self.dirty = False
        elif model_hints:
            prompt = app.library.prompt(skip=self.skipped)
            if prompt is None:
                self.run_hints = False
            else:
                self.start_suggest(prompt, False)

    def start_suggest(self, prompt, manual):
        rid, body = prompt
        settings = Settings.from_store(self.app.store)
        self.app.notice(f"{settings.model} · Reading a user passage locally…")
        self.submit("suggest", (rid, manual, settings), ai.suggest_record, body,
                    list(self.app.library.projects.values()), settings)

    def finished(self, job, context, result):
        app = self.app
        if job == "question":
            if not context.is_set():
                app.ask.receive(result)
            if model := result.get("generation_model"):
                def placement(_status, uses_cpu):
                    if uses_cpu and not context.is_set():
                        app.ask.status.set(f"{app.ask.status.get()} {model} is using CPU for generation.")

                app.model_controls.check(model, placement, after_inference=True)
        elif job == "search":
            if app.find.query.get().strip() == context:
                app.find.refresh(semantic=result)
        elif job == "index":
            self.pending = bool(result["pending"])
            app.index_progress.configure(maximum=max(1, result["total"]), value=result["indexed"])
            self.status(f"Nomic · {result['indexed']}/{result['total']} passages indexed"
                        + (f" · {result['failed']} failed" if result["failed"] else ""))
            if app.find.query.get().strip() and not self.dirty and not self.pending:
                app.find.request_semantic()
        elif job == "suggest":
            rid, manual, settings = context
            model = settings.model
            app.model_controls.check(model, after_inference=True)
            if not manual and (not app.hints.get() or not app.model_hints.get()):
                return
            count = app.library.queue_local(rid, result, model=model)
            app.review.refresh()
            app.book.tab(app.review, text=f"Review  ({len(app.library.proposals)})")
            if manual and count:
                app.book.select(app.review)
            app.notice(f"{model} · {count} new suggestions awaiting review")

    def close(self):
        self.cancel_question()
        if self.timer:
            self.app.root.after_cancel(self.timer)
        self.pool.shutdown(wait=False, cancel_futures=True)
