"""Local authenticated HTTP + JSON API powering Engram's modern minimalist UI."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path, PureWindowsPath
import secrets
import sqlite3
import threading
from tempfile import TemporaryDirectory
import time
from urllib.parse import parse_qs, unquote, urlparse

from . import (
    chat_history,
    intelligence,
    local_model,
    memory,
    model_settings,
    monitor,
    policy,
    questions,
    recovery,
    timeline,
    trial,
    views,
    windows,
)
from .conversation_catalog import ALL_PROVIDERS, PROVIDERS, _catalog
from .catalog import import_projects
from .conversations import import_conversations
from .dashboard import _dashboard_rows, _display
from .export import export_library
from .jobs import LocalJobs
from .library import KINDS as ITEM_KINDS, STATES as ITEM_STATES, Library
from .model_settings import estimate_tokens
from .purge import purge
from .scanner import Scanner
from .store import Store, now
from .threads import _ORIGIN, _PROVIDERS, _title, get_thread, thread_label
from .work_queue import PREFERENCES, WorkQueue


WEB_ROOT = Path(__file__).resolve().parent / "web_ui"
KINDS = sorted(ITEM_KINDS)
STATES = sorted(ITEM_STATES)
RELATIONS = ("implements", "addresses", "blocks", "adopts", "settles")


def _overlaps(first: Path, second: Path) -> bool:
    return first.is_relative_to(second) or second.is_relative_to(first)


def _utc(value: str | None, default: str = "Never") -> str:
    if not value:
        return default
    try:
        timestamp = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return "Unavailable"
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _native_dialog(kind: str, **kwargs) -> str:
    """Keep the picker and its temporary Tcl interpreter on the requesting thread."""
    import tkinter as tk
    from tkinter import filedialog

    picker = {"open_file": filedialog.askopenfilename, "save_file": filedialog.asksaveasfilename,
              "choose_dir": filedialog.askdirectory}[kind]
    root = tk.Tk()
    try:
        root.withdraw()
        root.attributes("-topmost", True)
        return picker(parent=root, **kwargs) or ""
    finally:
        root.destroy()


def _ordered(rows, key):
    return sorted(rows, key=lambda row: (row[key].casefold(), row["id"]))


class EngramService:
    """Thread-safe facade owning Engram's SQLite store, Library, and background loops."""

    def __init__(self, home: Path, *, local_ai: bool = True, background: bool = True):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.local_ai = local_ai
        self._db_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="engram-db")
        self._work_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="engram-work")
        self._import_lock = threading.Lock()
        self._watch_cancel = threading.Event()
        self._stop = threading.Event()
        self._shutdown_event = threading.Event()
        self.hide_event = threading.Event()
        self.search_requested = threading.Event()
        self.tray_available = False
        self._watch_lock = threading.Lock()
        self._scan_lock = threading.Lock()
        self.revision = 0
        self.privacy_revision = 0
        self.view_conflicts = []

        self.notice = "Ready"
        self.problems: list[str] = []
        self.watch_problems: list[str] = []
        self.watch_status = ""
        self.pending_files = 0
        self.busy_scan = False
        self.importing = False
        self.ai_status = "Local AI disabled" if not local_ai else f"{local_model.embed_label()} · Waiting for local index"
        self.index_progress = 0
        self.index_stats = None
        self.index_revision = 0
        self.manual_review = None
        self.model_status = ""
        self.model_warning = ""
        self.scanners: dict[str, Scanner] = {}
        self.findings: dict[str, dict] = {}
        self.findings_scanned = False
        self.findings_scanning = False
        self.findings_message = "Inspect linked memories and repeated passages across your library."
        self.ask_cancel = threading.Event()
        self._history_preview = None
        self._watch_due = 0.0
        self._last_scan_due = 0.0
        self._model_check = None
        self._ai_readers = 0

        def _init_db():
            self.store = Store(self.home / "engram.sqlite")
            self.library = Library(self.store)
            self.queue = WorkQueue(self.store)
            self.queue.recover()
            self.jobs = LocalJobs(self)
            # A previous session may have stopped partway through a batched import.
            if self.store.get("index_chats_only") or self.store.get("filter_one_offs"):
                self._sync_chats()
            return self.store.path

        self.db_path = self._run(_init_db)
        self.vec_path = self.home / "vectors.sqlite3"
        self._bg_thread = None
        self._ai_thread = None
        if background:
            self._bg_thread = threading.Thread(target=self._maintenance_loop, daemon=True, name="engram-bg")
            self._bg_thread.start()
            if local_ai:
                self._run(lambda: self._schedule_model_check(model_settings.Settings.from_store(self.store).model))
                self._ai_thread = threading.Thread(target=self.jobs.run, daemon=True, name="engram-ai")
                self._ai_thread.start()

    def _run(self, fn):
        return self._db_pool.submit(fn).result()

    def _views_sync(self, *, confirm=False):
        # Each saved copy's path includes a content digest. A new edit between
        # the prompt and the reply needs a fresh confirmation.
        previous, self.view_conflicts = self.view_conflicts, []

        def approve(copies):
            paths = list(map(str, copies))
            if confirm and paths == previous:
                return True
            self.view_conflicts = paths
            return False

        try:
            views.generate_library(self.home / "Views", self.library, confirm=approve)
            self.notice = f"Saved · Markdown in {self.home / 'Views'}"
        except (OSError, ValueError) as exc:
            self.notice = f"Database saved. Views need attention. {exc}"

    def _invalidate_findings_locked(self):
        self.revision += 1
        self.findings.clear()
        self.findings_scanned = False
        self.findings_message = "Library changed. Find connections again."

    def _changed_locked(self):
        self.jobs.invalidate()
        self._invalidate_findings_locked()
        self._views_sync()

    @contextmanager
    def _privacy_edit(self, *, only_if_changed=False):
        # A purge or exclusion can commit before vector or Markdown cleanup
        # fails. Publish the change even on error, but leave rejected edits alone.
        before = self.store.ai_epoch()
        completed = False
        try:
            yield
            completed = True
        finally:
            if (completed and not only_if_changed) or self.store.ai_epoch() != before:
                self.privacy_revision += 1
                self.ask_cancel.set()
                self._history_preview = None
                self.store.invalidate_index()
                self._invalidate_findings_locked()
                self.jobs.invalidate(reset=True)
                self.library.rebuild()
                self._views_sync()

    def _maintenance_loop(self):
        while not self._stop.wait(1.0):
            now_mono = time.monotonic()
            if now_mono >= self._last_scan_due:
                self._last_scan_due = now_mono + 4.5
                try:
                    self._tick_scan()
                except Exception:
                    pass
            if now_mono >= self._watch_due:
                # Retry a deferred check promptly once power or load permits it.
                self._watch_due = now_mono + 5.0
                try:
                    self._tick_watch(manual=False)
                except Exception:
                    pass

    def _tick_scan(self):
        if self.importing or self._stop.is_set() or not self._scan_lock.acquire(blocking=False):
            return

        def settings():
            return (self.store.get("paused", False), list(self.store.get("roots", [])),
                    list(self.store.get("exclusions", [])))

        try:
            paused, roots, exclusions = self._run(settings)
            if paused:
                self.notice = "Paused · Your saved passages remain searchable."
                return
            self.busy_scan = bool(roots)
            scans = [(r, self.scanners.setdefault(r, Scanner()).scan(Path(r), exclusions)) for r in roots]

            def apply():
                # Filesystem reads run without the DB lock. Discard scans that lost approval in the meantime.
                if self.importing or self._stop.is_set() or settings() != (paused, roots, exclusions):
                    return
                added, problems, pending = [], [], 0
                # Reconciliation can commit a rename, deletion or reappearance
                # without adding a revision. Exclude routine last_scan writes.
                before = self.store.db.total_changes
                try:
                    for folder, scan in scans:
                        added.extend(self.store.reconcile(folder, scan))
                        problems.extend(scan.problems)
                        pending += scan.pending
                finally:
                    if self.store.db.total_changes != before:
                        self._invalidate_findings_locked()
                        self.jobs.invalidate(capture=True)
                self.problems = problems
                self.pending_files = pending
                if roots:
                    self.store.set("last_scan", now())
                    self.notice = (f"{len(added)} new revisions · {pending} settling · "
                                   f"{len(problems) + len(self.watch_problems)} issues")
                if (self.store.get("last_backup", "")[:10] != now()[:10]
                        and not windows.on_battery() and not windows.heavy_load()
                        and self.store.db.execute("SELECT 1 FROM revisions UNION ALL SELECT 1 FROM events LIMIT 1").fetchone()):
                    recovery.daily_backup(self.store, self.home / "backups")
                    self.store.set("last_backup", now())

            self._run(apply)
        except Exception as exc:
            self.problems = [f"Scan failed ({type(exc).__name__})"]
            self.notice = "Check Status for scan or backup errors."
        finally:
            self.busy_scan = False
            self._scan_lock.release()

    def _reset_watch(self):
        # The event identifies the approved settings and stops discovery between
        # projects. Never reuse it if the same folder is approved again.
        self._watch_cancel.set()
        self._watch_cancel = threading.Event()
        self._watch_due = 0.0

    def _tick_watch(self, *, manual: bool = False):
        # A manual check may follow a cancelled scan of a different parent.
        if not self._watch_lock.acquire(blocking=manual):
            return
        try:
            self._scan_projects(manual)
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
            self.watch_problems = [f"Project scan failed ({type(exc).__name__})"]
            self.watch_status = "Check Status for project tracking issues."
        finally:
            self._watch_lock.release()

    def _scan_projects(self, manual):
        def config():
            return (self.store.get("project_root", ""), self.store.get("exclusions", []),
                    self._watch_cancel, self.store.get("paused", False), self.importing)

        snapshot = self._run(config)
        parent, exclusions, cancelled, paused, importing = snapshot
        if not parent or paused or importing or self._stop.is_set():
            return
        if not manual and (windows.on_battery() or windows.heavy_load()):
            return
        self._watch_due = time.monotonic() + 300.0
        self.watch_status = "Looking for project changes…"
        scan = monitor.discover(parent, exclusions, cancelled)
        updates = monitor.apply_updates(self.library, scan)

        def apply():
            # Yield the database worker to interactive requests between batches.
            if self._stop.is_set() or config() != snapshot:
                return False
            for _ in range(12):
                try:
                    next(updates)
                except StopIteration:
                    return False
            return True

        def publish():
            if scan.created or scan.commits or scan.documents or scan.changed_heads:
                self.library.rebuild()
                self._changed_locked()
            if config() != snapshot or self._stop.is_set():
                self.watch_status = ""
                return
            self.watch_problems = list(scan.problems)
            self.watch_status = (
                f"{scan.created} new projects · {scan.documents} READMEs · "
                f"{scan.commits} commits · {len(scan.problems)} issues"
            )
            self.store.set("project_check", now())

        try:
            while self._run(apply):
                pass
        finally:
            self._run(publish)

    # --- State & Theme ---
    def get_state(self):
        def _build():
            projects_count = len(self.library.projects)
            revisions_count = self.store.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
            roots = self.store.get("roots", [])
            if not roots and not projects_count and not revisions_count:
                initial_tab = "status"
            elif projects_count:
                initial_tab = "dashboard"
            else:
                initial_tab = "search"
            return dict(
                dark=bool(self.store.get("dark", False)),
                tray_available=self.tray_available,
                revision=self.revision,
                privacy_revision=self.privacy_revision,
                ai_epoch=json.dumps(self.store.ai_epoch()),
                view_conflicts=self.view_conflicts,
                review_count=self._review_count(),
                organizing=policy.organizing(self.library),
                index_chats_only=self.store.get("index_chats_only", False),
                generation_status=self.jobs.generation.state if self.local_ai else "Local AI disabled",
                ai_status=self.ai_status,
                index_progress=self.index_progress,
                index_stats=self.index_stats,
                index_revision=self.index_revision,
                manual_review=self.manual_review,
                footer_notice=self.notice,
                model_warning=self.model_warning,
                ai_available=self.store.ai_available(),
                privacy_pause=self.store.get("privacy_pause"),
                background_ai_paused=bool(self.store.get("background_ai_paused", False)),
                paused=bool(self.store.get("paused", False)),
                watch_status=self.watch_status,
                projects_count=projects_count,
                revisions_count=revisions_count,
                initial_tab=initial_tab,
                importing=self.importing,
                local_ai=self.local_ai,
            )

        return self._run(_build)

    def set_theme(self, dark: bool | None = None):
        def _do():
            next_val = (not bool(self.store.get("dark", False))) if dark is None else bool(dark)
            self.store.set("dark", next_val)
            return {"dark": next_val}

        return self._run(_do)

    # --- Dashboard ---
    def get_dashboard(self):
        def _build():
            rows, tasks, ideas = _dashboard_rows(self.library)
            projects = []
            for pid, name, stamp in rows:
                overview = timeline.overview(self.library, pid)
                project = self.library.projects.get(pid, {})
                projects.append(dict(
                    id=pid,
                    name=name,
                    status=project.get("status", "active"),
                    open_work=tasks[pid] + ideas[pid],
                    open_tasks=tasks[pid],
                    unfinished_ideas=ideas[pid],
                    last_activity=stamp.date().isoformat() if stamp else None,
                    summary=_display(overview["summary"], "Project details are unavailable.", 260),
                    stale=[
                        dict(
                            item_id=item["item_id"],
                            label=item["label"],
                            likely_complete="Likely complete" in item["label"],
                            text=_display(item["text"], "Saved work", 140),
                            written=(item["written"] or "")[:10],
                        )
                        for item in overview["stale"][:5]
                    ],
                    stale_count=len(overview["stale"]),
                ))
            return dict(
                metrics=dict(
                    active_projects=len(rows),
                    open_tasks=sum(tasks.values()),
                    unfinished_ideas=sum(ideas.values()),
                ),
                projects=projects,
                ai_available=self.store.ai_available(),
            )

        return self._run(_build)

    # --- Search ---
    @contextmanager
    def _ai_reader(self):
        # Windows cannot replace a database file while an inference reader holds it open.
        def enter():
            self._ai_readers += 1
            self.jobs.interrupt_context()
            return self.store.ai_epoch()

        def leave():
            self._ai_readers -= 1

        epoch = self._run(enter)
        try:
            yield epoch
        finally:
            if not self._stop.is_set():
                self._run(leave)

    def search(self, query="", source="", since="", until="", project_id=None, semantic=False):
        for stamp in (since, until):
            if stamp:
                date.fromisoformat(stamp)
        sem_hits = ()
        if semantic and self.local_ai and len(query.strip()) >= 2 and not query.strip().startswith('"'):
            if self.vec_path.is_file():
                try:
                    with self._ai_reader() as epoch:
                        sem_hits = tuple(intelligence.lookup(self.vec_path, query.strip(), self.db_path, epoch))
                except Exception:
                    sem_hits = ()

        def _build():
            pid = project_id if project_id and project_id != "all" else None
            rows = intelligence.search_results(self.library, query, source, since, until, pid, sem_hits)
            projects = [dict(id=p["id"], name=p["name"]) for p in _ordered(self.library.projects.values(), "name")]
            ai_ok = self.store.ai_available()
            results = []
            for row in rows:
                is_card = bool(row.get("card"))
                threaded = bool(not is_card and thread_label(row["origin"]) != row["origin"])
                results.append(dict(
                    id=row["id"],
                    source_id=row.get("source_id"),
                    path=row.get("path", ""),
                    card=is_card,
                    project_id=row.get("project_id"),
                    origin=row["origin"],
                    thread_label=thread_label(row["origin"])[:190] if not is_card else row["origin"],
                    speaker=row.get("speaker", ""),
                    written=(row.get("written") or "")[:10],
                    captured=row.get("captured", ""),
                    uncertain=bool(row.get("uncertain")),
                    deleted=bool(row.get("deleted")),
                    warning=bool(row.get("warning")),
                    body=row["body"],
                    passage=row["passage"],
                    offset=row["offset"],
                    threaded=threaded,
                    can_remember=(not is_card and self.store.can_remember(row["id"])),
                    can_suggest=(not is_card and row.get("speaker") in {"user", "assistant"}
                                 and ai_ok and bool(self.store.ai_body(row["id"]).strip())),
                ))
            return dict(
                results=results,
                mode="Words + vectors" if sem_hits else "Words",
                projects=projects,
            )

        return self._run(_build)

    def _check_selection(self, revision_id, start, end, quote):
        row = self.store.db.execute("SELECT body FROM revisions WHERE id=?", (revision_id,)).fetchone()
        if (not row or type(start) is not int or type(end) is not int or not 0 <= start < end <= len(row[0])
                or (quote is not None and row[0][start:end] != quote)):
            raise ValueError("The selected passage does not match the saved source. Refresh and select it again.")

    def exclude_span(self, revision_id: str, start: int, end: int, quote=None):
        def _do():
            self._check_selection(revision_id, start, end, quote)
            with self._privacy_edit():
                self.store.forget_span(revision_id, start, end)
            self.notice = "Selection excluded from AI. Manual search still includes the original."
            return dict(ok=True, notice=self.notice)

        return self._run(_do)

    def remember_span(self, revision_id: str, start: int, end: int, quote=None):
        def _do():
            self._check_selection(revision_id, start, end, quote)
            with self._privacy_edit():
                self.store.remember_span(revision_id, start, end)
                intelligence.prune_excluded(self.store)
            self.queue.request(revision_id)
            self.notice = "Passage allowed as new evidence. Older copies remain excluded."
            return dict(ok=True, notice=self.notice)

        return self._run(_do)

    def suggest_revision(self, revision_id: str):
        def _do():
            if not self.store.ai_available() or not self.store.ai_body(revision_id).strip():
                raise ValueError("Choose an eligible saved user or assistant passage and check AI access in Status.")
            if not self.queue.request(revision_id):
                raise ValueError("Could not queue this passage for review.")
            self.jobs.next_queue_check = 0
            self.notice = "Local suggestion queued for review."
            return dict(ok=True, notice=self.notice)

        return self._run(_do)

    def purge_source(self, source_id: str):
        if self.importing:
            raise ValueError("Wait for the current import to finish before purging.")

        def _do():
            if self.importing:
                raise ValueError("Wait for the current import to finish before purging.")
            self.ask_cancel.set()
            self.jobs.invalidate(reset=True)
            with self._privacy_edit():
                purge(self.library, source_id, self.home / "Views")
            self.notice = "Source purged from Engram. Original files were left in place."
            return dict(ok=True, notice=self.notice)

        return self._run(_do)

    # --- Ask ---
    def ask_question(self, question: str, project_id=None, since="", until="", history=()):
        self.ask_cancel.set()
        cancel = threading.Event()
        self.ask_cancel = cancel
        pid = project_id if project_id and project_id != "all" else None
        hist = [(str(q), str(a)) for q, a in (history or ()) if q is not None and a is not None]
        if not self.local_ai:
            return questions.result("Local AI is disabled in this session. Start Engram with Ollama running.")
        with self._ai_reader():
            response = questions.respond(self.db_path, question, pid, since, until, hist, cancelled=cancel)

            def finish():
                if cancel.is_set():
                    return questions.result("The library or model changed. Ask again to use the current evidence.")
                if model := response.get("generation_model"):
                    self._schedule_model_check(model)
                    if response.get("generation_available") is False:
                        self.jobs.generation.failed()
                    elif not self.jobs.active:
                        self.jobs.generation.ready()
                return response

            return self._run(finish)

    def cancel_ask(self):
        self.ask_cancel.set()
        return {"ok": True}

    # --- Conversations & Threads ---
    def _sync_chats(self, *, key=None, enabled=None, exchange=None):
        if enabled is None:
            enabled = self.store.get("filter_one_offs", False)
        changed = 0
        with self._privacy_edit(only_if_changed=True):
            if enabled or key is not None or self.store.history_sources():
                changed = chat_history.apply_history(self.store, self.library.projects, key=key,
                                                     enabled=enabled, exchange=exchange)
            chat_history.sync_chat_jobs(self.store)
        return changed

    def set_chat_history(self, key, enabled, exchange=None):
        if (not isinstance(key, str) or type(enabled) is not bool
                or exchange is not None and not isinstance(exchange, str)):
            raise ValueError("Select a chat and its history setting.")

        def change():
            if self.importing:
                raise ValueError("Wait for the import to finish.")
            self._sync_chats(key=key, enabled=enabled, exchange=exchange)
            return dict(ok=True)
        return self._run(change)

    def get_conversations(self, query="", provider=ALL_PROVIDERS):
        def _build():
            groups = _catalog(self.store)
            hidden = self.store.history_sources()
            whole = self.store.history_sources(whole_only=True)
            terms = query.casefold().split()
            items = []
            for key, group in groups.items():
                if not group.matches(provider or ALL_PROVIDERS, terms):
                    continue
                turns = []
                for number, row in group.turns:
                    turns.append(dict(
                        id=row["id"],
                        turn=number,
                        speaker=row["speaker"],
                        role="You" if row["speaker"] == "user" else "Assistant",
                        written="Date uncertain" if row["uncertain"] else row["written"][:10],
                        body=row["body"],
                        history_only=row["source_id"] in hidden,
                        can_remember=self.store.can_remember(row["id"]),
                    ))
                size = len(turns)
                excluded = sum(t["history_only"] for t in turns)
                if group.activity and turns:
                    summary = "Standalone prompt" if turns[0]["speaker"] == "user" else "Standalone reply"
                else:
                    summary = f"{size} {'turn' if size == 1 else 'turns'}"
                    if 0 < excluded < size:
                        summary += f" · {excluded} in history only"
                items.append(dict(
                    key=f"{key[0]}::{key[1]}",
                    provider=group.provider,
                    title=group.title if len(group.title) < 160 else group.title[:159] + "…",
                    summary=summary,
                    activity=group.activity,
                    history_only=excluded == size,
                    edit_exchanges=key[0] == "gemini" and size > 1 and not any(
                        row["source_id"] in whole for _, row in group.turns),
                    turns=turns,
                ))
            return dict(providers=[ALL_PROVIDERS, *PROVIDERS], conversations=items)

        return self._run(_build)

    def get_thread(self, revision_id: str):
        def _build():
            turns = get_thread(self.store, revision_id)
            if not turns:
                raise ValueError("Conversation thread unavailable.")
            selected = next((r for r in turns if r["id"] == revision_id), turns[0])
            origin = _ORIGIN.fullmatch(selected["origin"])
            title = _title(origin) if origin else selected["origin"]
            if origin and origin["activity"]:
                title = " ".join(turns[0]["body"].split())[:96]
            provider = _PROVIDERS[origin["provider"]] if origin else "Source"
            return dict(
                title=title if len(title) <= 160 else title[:159] + "…",
                provider=provider,
                selected_id=revision_id,
                turns=[
                    dict(
                        id=r["id"],
                        turn=_ORIGIN.fullmatch(r["origin"])["turn"] or str(number),
                        speaker=r["speaker"],
                        role=r["speaker"].capitalize(),
                        written=r["written"][:10] + (" (estimated)" if r["uncertain"] else ""),
                        body=r["body"],
                    )
                    for number, r in enumerate(turns, 1)
                ],
            )

        return self._run(_build)

    def get_evidence(self, revision_id: str):
        def _build():
            row = self.store.db.execute(
                "SELECT id, origin, speaker, written, captured, body FROM revisions WHERE id=?",
                (revision_id,),
            ).fetchone()
            if not row:
                raise ValueError("Evidence unavailable.")
            return dict(row)

        return self._run(_build)

    # --- Review, Activity, Trial ---
    def _review_count(self):
        if not policy.organizing(self.library):
            return len(self.library.proposals)
        return sum(not policy.optional_report(p) for p in self.library.proposals.values())

    def get_review(self, optional=False):
        def _build():
            organizing = policy.organizing(self.library)
            pending = self._review_count()
            proposals = []
            for proposal in self.library.proposals.values():
                if organizing and policy.optional_report(proposal) != optional:
                    continue
                target, defaults = self.library.review_defaults(proposal["id"])
                engine = proposal.get("engine", "rules-v1")
                details = [
                    proposal.get("action", "create").capitalize(),
                    engine,
                    proposal.get("strength"),
                    proposal.get("speaker"),
                    proposal.get("assessment"),
                    proposal.get("uncertainty"),
                    proposal.get("reason"),
                ]
                for relation in proposal.get("relations", []):
                    other = self.library.items.get(relation["target_id"], {})
                    details.append(f"{relation['type']} → {other.get('title', 'unavailable')}")
                provenance = " · ".join(str(v).replace("_", " ") for v in details if v)
                target_out = None
                if target:
                    target_out = dict(
                        id=target["id"],
                        title=target["title"],
                        state=target["state"],
                        evidence=sorted(target["evidence"], key=lambda e: e.get("written", ""), reverse=True),
                    )
                proposals.append(dict(
                    id=proposal["id"],
                    title=proposal["title"],
                    action=proposal.get("action", "create"),
                    target_id=proposal.get("target_id"),
                    provenance=provenance,
                    defaults=defaults,
                    incoming=proposal.get("evidence") or [proposal],
                    target=target_out,
                    review_only=proposal.get("action") == "review",
                ))
            projects = [dict(id=p["id"], name=p["name"]) for p in _ordered(self.library.projects.values(), "name")]
            existing_items = [
                dict(
                    id=item["id"],
                    title=item["title"],
                    project=self.library.projects.get(item["project_id"], {}).get("name", "Unfiled"),
                    state=item["state"],
                    date=max((e["written"] for e in item["evidence"]), default="")[:10],
                )
                for item in _ordered(self.library.items.values(), "title")
            ]
            return dict(proposals=proposals, projects=projects, items=existing_items, kinds=KINDS, states=STATES,
                        organizing=organizing, pending=pending, optional=len(self.library.proposals) - pending)

        return self._run(_build)

    def _record_trial_sample(self, elapsed):
        if elapsed is None:
            return
        started = self.store.get("trial_started")
        if not started:
            return
        from datetime import timedelta
        stamp = now()
        if datetime.fromisoformat(stamp) < datetime.fromisoformat(started) + timedelta(days=7):
            samples = self.store.get("trial_review_seconds", [])
            self.store.set("trial_review_seconds", [*samples[-499:], [stamp, round(float(elapsed), 3)]])

    def review_accept(self, proposal_id: str, edits=None, operation=None, target_id=None, elapsed=None):
        def _do():
            kw = dict(edits or {})
            if operation:
                kw["operation"] = operation
            if target_id is not None:
                kw["target_id"] = target_id
            self.library.accept(proposal_id, **kw)
            self._record_trial_sample(elapsed)
            self._changed_locked()
            return dict(ok=True, review_count=self._review_count())

        return self._run(_do)

    def review_dismiss(self, proposal_id: str, elapsed=None):
        def _do():
            self.library.dismiss(proposal_id)
            self._record_trial_sample(elapsed)
            self._changed_locked()
            return dict(ok=True, review_count=self._review_count())

        return self._run(_do)

    def get_activity(self):
        def _build():
            history = self.library.history()
            out = []
            for entry in sorted(history, key=lambda e: e["seq"], reverse=True):
                undo_event = entry["action"] == "Undo"
                status = "" if undo_event else ("Active" if entry["active"] else "Undone")
                changes = [
                    dict(field=field.replace("_", " ").capitalize(), old=entry.get("previous", {}).get(field, "—"), new=value)
                    for field, value in entry.get("changes", {}).items()
                ]
                proofs = [
                    dict(written=p.get("written", ""), role=p.get("role", "source"), quote=p["quote"])
                    for p in entry.get("evidence", [])
                    if self.store.ai_text(p["quote"])
                ]
                out.append(dict(
                    seq=entry["seq"],
                    at=entry["at"][:16].replace("T", " "),
                    actor=entry["actor"].capitalize(),
                    action=entry["action"],
                    summary=entry["summary"],
                    status=status,
                    active=bool(entry["active"] and not undo_event),
                    changes=changes,
                    evidence=proofs,
                ))
            return dict(entries=out)

        return self._run(_build)

    def undo_preview(self, seq: int):
        def _build():
            deps = self.library.undo_preview(int(seq))["dependent"]
            history = {e["seq"]: e for e in self.library.history()}
            items = []
            for dep in deps:
                later = history.get(dep)
                if later:
                    detail = f" · {later['summary']}" if later["summary"] else ""
                    items.append(f"{later['action']}{detail} (#{dep})")
                else:
                    items.append(f"Generated suggestion update (#{dep})")
            entry = history.get(int(seq), {})
            return dict(dependent=deps, summaries=items, is_automation=entry.get("actor") == "automation")

        return self._run(_build)

    def undo_event(self, seq: int, cascade: bool = False):
        def _do():
            self.library.undo(int(seq), cascade=bool(cascade))
            self._changed_locked()
            return dict(ok=True)

        return self._run(_do)

    def get_trial(self):
        def _build():
            started = self.store.get("trial_started")
            if not started:
                return dict(started=False)
            result = trial.summarize(self.store)
            audit = result["skipped_audit"]
            audit["samples"] = [
                dict(revision_id=rid, quote=segments[0][1])
                for rid in audit["revision_ids"] if (segments := self.store.ai_segments(rid))
            ]
            return dict(started=True, summary=result)

        return self._run(_build)

    def start_trial(self):
        def _do():
            self.store.set("trial_started", now())
            return dict(ok=True)

        return self._run(_do)

    # --- Projects, Items, Links, Timeline ---
    def get_projects(self):
        def _build():
            retired = {
                link["target_id"]
                for link in self.library.relationships.values()
                if link["type"] == "supersedes" and self.library.safe_relation(link)
            }
            project_list = [dict(id="unfiled:", name="Unfiled", status="", description="Items without a project appear here.", aliases=[], unfiled=True)]
            for project in _ordered(self.library.projects.values(), "name"):
                project_list.append(dict(
                    id=project["id"],
                    name=project["name"],
                    status=project["status"],
                    description=project["description"] or "",
                    aliases=list(project["aliases"]),
                    unfiled=False,
                ))
            items_by_project: dict[str, list] = {}
            all_items = []
            for item in _ordered(self.library.items.values(), "title"):
                key = item["project_id"] or "unfiled:"
                state = "Likely complete" if item.get("assessment") == "likely_complete" else item["state"]
                review_links = False
                if item["id"] in retired:
                    state = "superseded"
                elif item["kind"] == "task" and self.library.task_review(item["id"]):
                    review_links = True
                links = []
                for link, _other in self.library.neighbors(item["id"]):
                    source = self.library.items[link["source_id"]]
                    target = self.library.items[link["target_id"]]
                    links.append(dict(
                        id=link["id"],
                        source_title=source["title"],
                        target_title=target["title"],
                        relation=link["type"],
                        evidence=[e["quote"] for e in link["evidence"]],
                    ))
                data = dict(
                    id=item["id"],
                    title=item["title"],
                    kind=item["kind"],
                    speaker=item.get("speaker"),
                    state=item["state"],
                    display_state=state,
                    review_links=review_links,
                    project_id=item["project_id"],
                    project_name=self.library.projects.get(item["project_id"], {}).get("name", "Unfiled"),
                    tags=list(item.get("tags", [])),
                    evidence=list(item["evidence"]),
                    links=links,
                    safe=self.library.safe_item(item),
                )
                items_by_project.setdefault(key, []).append(data)
                all_items.append(data)
            return dict(
                projects=project_list,
                items_by_project=items_by_project,
                all_items=all_items,
                kinds=KINDS,
                states=STATES,
                relations=list(RELATIONS),
            )

        return self._run(_build)

    def save_project(self, name: str, description="", aliases=(), status="active", project_id=None):
        def _do():
            if isinstance(aliases, str):
                alias_list = [a.strip() for a in aliases.split(",") if a.strip()]
            else:
                alias_list = [str(a).strip() for a in aliases if str(a).strip()]
            pid = self.library.project(name, description, alias_list, status, project_id=project_id)
            self._changed_locked()
            return dict(ok=True, id=pid)

        return self._run(_do)

    def save_item(self, title: str, kind="note", state="mentioned", project_id=None, item_id=None,
                  revision_id=None, quote=None, tags=()):
        def _do():
            pid = None if not project_id or project_id == "unfiled:" else project_id
            tag_list = [t.strip() for t in (tags.split(",") if isinstance(tags, str) else tags) if t.strip()]
            iid = self.library.manual(
                title, kind, state, pid, item_id=item_id, revision_id=revision_id, quote=quote, tags=tag_list,
            )
            self._changed_locked()
            return dict(ok=True, id=iid)

        return self._run(_do)

    def merge_items(self, keep_id: str, other_id: str):
        def _do():
            self.library.merge(keep_id, other_id)
            self._changed_locked()
            return dict(ok=True)

        return self._run(_do)

    def forget_item(self, item_id: str):
        def _do():
            with self._privacy_edit():
                self.library.forget(item_id=item_id)
            return dict(ok=True)

        return self._run(_do)

    def add_link(self, source_id: str, target_id: str, relation: str):
        def _do():
            source = self.library.items[source_id]
            target = self.library.items[target_id]
            proof = source["evidence"] + target["evidence"]
            self.library.link(source_id, target_id, relation, project_id=source["project_id"], evidence=proof)
            self._changed_locked()
            return dict(ok=True)

        return self._run(_do)

    def remove_link(self, link_id: str):
        def _do():
            self.library.unlink(link_id)
            self._changed_locked()
            return dict(ok=True)

        return self._run(_do)

    def get_timeline(self, project_id: str):
        def _build():
            project = self.library.projects.get(project_id, {})
            overview = timeline.overview(self.library, project_id)
            return dict(
                name=project.get("name", "Unfiled"),
                summary=overview["summary"] or "No summary is available yet.",
                entries=overview["entries"],
                stale=overview["stale"],
            )

        return self._run(_build)

    # --- Connections ---
    def get_connections(self):
        return self._run(lambda: dict(
            scanned=self.findings_scanned,
            scanning=self.findings_scanning,
            message=self.findings_message,
            findings=self._serialize_findings(),
        ))

    def _serialize_findings(self):
        names = {k: p["name"] for k, p in self.library.projects.items()}
        out = []
        for finding in self.findings.values():
            left, right = finding["left"], finding["right"]
            if left.get("written") and right.get("written") and left["written"] > right["written"]:
                earlier, later = right, left
            else:
                earlier, later = left, right

            def pack(fact):
                return dict(
                    label=fact.get("label", ""),
                    written=(fact.get("written") or "")[:10] or "Undated",
                    project=names.get(fact.get("project_id"), "Unfiled"),
                    text=fact.get("text", ""),
                    revision_id=fact.get("revision_id"),
                    project_id=fact.get("project_id"),
                    item_id=fact.get("item_id"),
                    item_title=self.library.items.get(fact.get("item_id"), {}).get("title", ""),
                    ambiguous=bool(fact.get("ambiguous")),
                )

            out.append(dict(
                id=finding["id"],
                kind=finding["kind"],
                reason=finding["reason"],
                preview=" ".join(later["text"].split()),
                can_combine=memory.can_combine(finding),
                earlier=pack(earlier),
                later=pack(later),
            ))
        return out

    def scan_connections(self):
        def begin():
            if self.findings_scanning:
                raise ValueError("A connections scan is already running.")
            self.findings_scanning = True
            self.findings_message = "Looking for connections…"
            return self.revision, self.store.ai_epoch()

        def finish():
            self.findings_scanning = False
            if snapshot != (self.revision, self.store.ai_epoch()):
                self.findings_message = "Library changed. Find connections again."
                return
            self.findings = {f["id"]: f for f in results or []}
            self.findings_scanned = results is not None
            if results is None:
                self.findings_message = "Could not read the library. Try again after indexing."
            elif results:
                self.findings_message = f"{len(results)} {'finding' if len(results) == 1 else 'findings'}"
            else:
                self.findings_message = "No connections found."

        snapshot = self._run(begin)
        results = None
        try:
            results = memory.analyze(self.db_path)
        except (sqlite3.Error, ValueError, OSError):
            pass
        finally:
            self._run(finish)
        return self.get_connections()

    def dismiss_connection(self, finding_id: str):
        def _do():
            finding = self.findings.get(finding_id)
            if not finding or self.findings_scanning:
                raise ValueError("Refresh connections and try again.")
            memory.hide(self.library, finding)
            self.findings.pop(finding_id, None)
            return dict(ok=True)

        return self._run(_do)

    def combine_connection(self, finding_id: str):
        def _do():
            finding = self.findings.get(finding_id)
            if not finding or self.findings_scanning or not memory.can_combine(finding):
                raise ValueError("This finding cannot be combined.")
            item_id = memory.combine(self.library, finding)
            self._changed_locked()
            return dict(ok=True, item_id=item_id)

        return self._run(_do)

    # --- Status, Watch, Automation, Model, Import ---
    def get_status(self, *, check_model=False):
        def _build():
            if check_model:
                self._schedule_model_check(model_settings.Settings.from_store(self.store).model)
            roots = list(self.store.get("roots", []))
            exclusions = list(self.store.get("exclusions", []))
            paused = bool(self.store.get("paused", False))
            latest = None
            if roots:
                latest = self.store.db.execute(
                    "SELECT MAX(r.captured) FROM revisions r JOIN sources s ON s.id=r.source_id WHERE s.root=?",
                    (roots[0],),
                ).fetchone()[0]
            warnings = self.store.db.execute("SELECT COUNT(*) FROM revisions WHERE warning=1").fetchone()[0]
            watching = self.store.get("project_root", "")
            totals = self.queue.totals()
            contexts = self.queue.context_totals()
            scan, counts = self.queue.rescan_status()
            privacy = self.store.get("privacy_pause")
            ai_paused = bool(self.store.get("background_ai_paused", False))
            model_cfg = model_settings.Settings.from_store(self.store)
            return dict(
                roots=[dict(path=r, is_inbox=(i == 0)) for i, r in enumerate(roots)],
                exclusions="\n".join(exclusions),
                capture_state="Paused" if paused else "Scanning…" if self.busy_scan else "Ready",
                paused=paused,
                pending_files=self.pending_files,
                last_scan=_utc(self.store.get("last_scan")),
                project_root=watching,
                project_check=_utc(self.store.get("project_check")) if watching else "Tracking off",
                inbox_captured=_utc(latest, "None yet" if roots else "Choose a folder"),
                last_backup=_utc(self.store.get("last_backup")),
                warnings=warnings,
                startup=bool(self.store.get("startup", False)),
                problems=list(self.problems + self.watch_problems),
                ai_available=self.store.ai_available(),
                privacy_pause=privacy,
                background_ai_paused=ai_paused,
                context_progress=dict(complete=contexts["complete"], total=sum(contexts.values()),
                                      failed=contexts["failed"], scanning=self.jobs.context_cursor != 0),
                ai_waiting=totals["pending"] + totals["running"],
                ai_failed=totals["failed"],
                generation_status=self.jobs.generation.state if self.local_ai else "Local AI disabled",
                index_progress=self.index_progress,
                index_stats=self.index_stats,
                ai_status=self.ai_status,
                model_status=self.model_status or (f"{model_cfg.model} · {'Local AI disabled' if not self.local_ai else 'Checking Ollama…'}"),
                model_warning=self.model_warning,
                watch_status=self.watch_status,
                rescan=(
                    dict(
                        state=scan[1],
                        complete=counts["complete"],
                        total=sum(counts.values()),
                    )
                    if scan else None
                ),
                projects=[dict(id=p["id"], name=p["name"]) for p in _ordered(self.library.projects.values(), "name")],
            )

        return self._run(_build)

    def add_folder(self, chosen: str | None = None, *, preview=False):
        path_str = chosen if chosen is not None else _native_dialog("choose_dir", title="Approve a folder for capture", mustexist=True)
        if not path_str:
            return {"cancelled": True}

        def _do():
            roots = list(self.store.get("roots", []))
            folder = Path(path_str).resolve(strict=True)
            if not folder.is_dir():
                raise ValueError("Choose a folder.")
            if _overlaps(folder, self.home.resolve()):
                raise ValueError("Choose a folder outside Engram’s data directory and its parents.")
            watching = self.store.get("project_root", "")
            if watching and _overlaps(folder, Path(watching)):
                raise ValueError("Choose a folder separate from tracked projects.")
            if any(_overlaps(folder, Path(r).resolve()) for r in roots):
                raise ValueError("Choose a folder that does not overlap another approved folder.")
            if preview:
                return dict(ok=True, path=str(folder))
            roots.append(str(folder))
            self.store.set("roots", roots)
            self._last_scan_due = 0.0
            return dict(ok=True, path=str(folder))

        return self._run(_do)

    def remove_folder(self, path_str: str):
        def _do():
            roots = [r for r in self.store.get("roots", []) if r != path_str]
            self.store.set("roots", roots)
            self.scanners.pop(path_str, None)
            return dict(ok=True)

        return self._run(_do)

    def set_inbox(self, path_str: str):
        def _do():
            roots = [r for r in self.store.get("roots", []) if r != path_str]
            if path_str in self.store.get("roots", []):
                roots.insert(0, path_str)
            self.store.set("roots", roots)
            return dict(ok=True)

        return self._run(_do)

    def save_exclusions(self, text: str):
        patterns = list(dict.fromkeys(line.strip().replace("\\", "/") for line in text.splitlines() if line.strip()))
        for pattern in patterns:
            path = PureWindowsPath(pattern)
            if path.anchor or ".." in path.parts or not path.parts:
                raise ValueError(f"Use a relative glob without parent segments. Check {pattern!r}.")

        def _do():
            self.store.set("exclusions", patterns)
            self._reset_watch()
            self.scanners.clear()
            self._last_scan_due = 0.0
            return dict(ok=True)

        return self._run(_do)

    def trigger_rescan(self):
        self._last_scan_due = 0.0
        self._work_pool.submit(self._tick_scan)
        self._work_pool.submit(self._tick_watch, manual=True)
        return {"ok": True}

    def toggle_pause(self):
        def _do():
            paused = not bool(self.store.get("paused", False))
            self.store.set("paused", paused)
            self._reset_watch()
            if not paused:
                self._last_scan_due = 0.0
            return dict(paused=paused)

        return self._run(_do)

    def toggle_startup(self, enabled: bool):
        def _do():
            previous = self.store.get("startup", False)
            windows.set_startup(bool(enabled))
            try:
                self.store.set("startup", bool(enabled))
            except sqlite3.Error:
                windows.set_startup(previous)
                raise
            return dict(startup=bool(enabled))

        return self._run(_do)

    def toggle_ai(self):
        def _do():
            if not self.store.ai_available():
                with self._privacy_edit():
                    self.store.resume_ai()
                    intelligence.prune_excluded(self.store)
            else:
                self.store.set("background_ai_paused", not bool(self.store.get("background_ai_paused", False)))
                self.jobs.invalidate()
            return dict(ok=True)

        return self._run(_do)

    def get_ai_failures(self):
        def _build():
            return dict(failures=[
                dict(
                    revision_id=rid,
                    path=f"{path} · Preference analysis" if op == PREFERENCES else path,
                    reason=reason,
                    operation=op,
                )
                for rid, path, reason, op in self.queue.failures()
            ])

        return self._run(_build)

    def retry_ai(self, revision_id=None, operation=None):
        def _do():
            self.jobs.retry(revision_id, operation)
            return dict(ok=True)

        return self._run(_do)

    def reindex(self):
        self._run(self.jobs.reindex)
        return {"ok": True}

    def preview_history(self, source="", project_id=None, since="", until=""):
        for stamp in (since, until):
            if stamp and date.fromisoformat(stamp).isoformat() != stamp:
                raise ValueError("Enter dates as YYYY-MM-DD.")
        if since and until and since > until:
            raise ValueError("The start date must be on or before the end date.")

        # Sampling an archive can take time. Use a separate reader so the
        # user can keep working, including changing privacy permissions.
        with self._ai_reader() as privacy, closing(Store.reader(self.db_path)) as reader:
            if not reader.ai_available() or reader.ai_epoch() != privacy:
                raise ValueError("AI is paused. Review privacy settings in Status first.")
            pid = project_id if project_id and project_id != "all" else None
            selected, sample, counts = WorkQueue(reader).historical(
                Library(reader), source=source, project=pid, since=since, until=until,
            )
            tokens = round(sum(estimate_tokens(b) for b in sample) / len(sample) * len(selected)) if sample else 0

        def _build():
            if not self.store.ai_available() or self.store.ai_epoch() != privacy:
                raise ValueError("AI permissions changed. Preview again before starting.")
            preview_id = secrets.token_hex(12)
            self._history_preview = (preview_id, privacy, selected)
            return dict(preview_id=preview_id, counts=counts, tokens=tokens, sample_size=len(sample),
                        selected_count=len(selected))

        return self._run(_build)

    def start_history(self, preview_id):
        def _do():
            if not self._history_preview:
                raise ValueError("Preview eligible records first.")
            expected, privacy, selected = self._history_preview
            if preview_id != expected:
                raise ValueError("This preview has been replaced. Preview the selection again.")
            if not self.store.ai_available() or privacy != self.store.ai_epoch():
                raise ValueError("AI permissions changed. Preview again before starting.")
            self.queue.start_rescan(selected)
            self.jobs.next_queue_check = 0
            self._history_preview = None
            return dict(ok=True)

        return self._run(_do)

    def toggle_history(self):
        def _do():
            scan = self.queue.active_rescan()
            if not scan:
                return dict(ok=False)
            self.queue.control_rescan(scan[0], "active" if scan[1] == "paused" else "paused")
            self.jobs.next_queue_check = 0
            return dict(ok=True)

        return self._run(_do)

    def cancel_history(self):
        def _do():
            scan = self.queue.active_rescan()
            if scan:
                self.queue.control_rescan(scan[0], "cancelled")
            return dict(ok=True)

        return self._run(_do)

    def backup(self, path_str: str | None = None):
        dest = path_str if path_str is not None else _native_dialog(
            "save_file", title="Save Engram backup", defaultextension=".sqlite3",
            initialfile=f"engram-backup-{datetime.now():%Y%m%d-%H%M%S}.sqlite3",
            filetypes=[("SQLite backup", "*.sqlite3 *.db"), ("All files", "*.*")]
        )
        if not dest:
            return {"cancelled": True}

        def _do():
            target = Path(dest)
            if target.exists() or target.is_symlink():
                raise FileExistsError("Choose a new filename. Existing files are kept intact.")
            with TemporaryDirectory(dir=target.parent) as directory:
                staged = Path(directory) / "backup.sqlite3"
                self.store.backup(staged)
                # Publish only a complete backup and never replace a concurrent writer.
                if os.name == "nt":
                    staged.rename(target)
                else:
                    os.link(staged, target)
            self.store.set("last_backup", now())
            self.notice = f"Backup saved · {dest}"
            return dict(ok=True, path=dest)

        return self._run(_do)

    def restore(self, path_str: str | None = None, *, preview=False):
        if self.busy_scan or self.importing:
            raise ValueError("Library busy. Wait for scans or imports to finish before restoring.")
        src = path_str if path_str is not None else _native_dialog(
            "open_file", title="Restore Engram backup", filetypes=[("SQLite backup", "*.sqlite3 *.db *.sqlite"), ("All files", "*.*")]
        )
        if not src:
            return {"cancelled": True}
        if preview:
            return dict(preview=True, path=str(Path(src).resolve(strict=True)))

        def _do():
            if (self.busy_scan or self.importing or self._watch_lock.locked() or self.findings_scanning
                    or self._ai_readers or self.jobs.active):
                raise ValueError("Library busy. Pause capture and background AI, then wait for current work to finish.")
            startup = self.store.get("startup", False)
            recovery.restore_checked(self.store, Path(src))
            self.ask_cancel.set()
            self._history_preview = None
            self.privacy_revision += 1
            self.jobs.invalidate(reset=True)
            self.library.rebuild()
            self.queue.recover()
            self.scanners.clear()
            self.problems = []
            self.watch_problems = []
            self.watch_status = ""
            self.pending_files = 0
            self.model_status = self.model_warning = ""
            self._schedule_model_check(model_settings.Settings.from_store(self.store).model)
            self._changed_locked()
            self.notice = "Backup restored. Capture is paused until you approve folders again."
            if startup:
                try:
                    windows.set_startup(False)
                except OSError as exc:
                    self.notice = f"Backup restored. Could not remove the Windows sign-in entry. {exc}"
            return dict(ok=True, notice=self.notice)

        return self._run(_do)

    def rebuild_views(self, *, confirm=False):
        def _do():
            self.library.rebuild()
            self.store.invalidate_index()
            self._views_sync(confirm=confirm)
            return dict(ok=not self.view_conflicts, notice=self.notice, conflicts=self.view_conflicts)

        return self._run(_do)

    def export(self, path_str: str | None = None):
        parent = path_str if path_str is not None else _native_dialog(
            "choose_dir", title="Choose a private location outside your inbox", mustexist=True
        )
        if not parent:
            return {"cancelled": True}

        def _do():
            out = export_library(self.library, Path(parent))
            return dict(ok=True, path=str(out))

        return self._run(_do)

    def index_projects_once(self, path_str: str | None = None, *, preview=False):
        chosen = path_str if path_str is not None else _native_dialog(
            "choose_dir", title="Choose a parent folder of projects", mustexist=True
        )
        if not chosen:
            return {"cancelled": True}
        parent = Path(chosen).resolve(strict=True)
        if not parent.is_dir():
            raise ValueError("Choose a parent folder of projects.")
        if preview:
            return dict(ok=True, path=str(parent))

        def _do():
            res = import_projects(self.library, parent)
            self._changed_locked()
            self.notice = f"{res['created']} new projects · {res['documents']} new README snapshots · {res['skipped']} skipped"
            return dict(ok=True, result=res, notice=self.notice)

        return self._run(_do)

    def choose_watch_folder(self, path_str: str | None = None, *, preview=False):
        chosen = path_str if path_str is not None else _native_dialog(
            "choose_dir", title="Choose the parent of your projects", mustexist=True
        )
        if not chosen:
            return {"cancelled": True}

        def _do():
            validated = monitor.validate(Path(chosen), self.home, self.store.get("roots", []))
            if preview:
                return validated
            self.store.set("project_root", validated)
            self._reset_watch()
            self.store.set("project_check", "")
            self.watch_problems = []
            return validated

        folder = self._run(_do)
        if not preview:
            self._work_pool.submit(self._tick_watch, manual=True)
        return dict(ok=True, path=folder)

    def stop_watch(self):
        def _do():
            self.store.set("project_root", "")
            self._reset_watch()
            self.store.set("project_check", "")
            self.watch_status = ""
            self.watch_problems = []
            return dict(ok=True)

        return self._run(_do)

    def check_watch_now(self):
        self._work_pool.submit(self._tick_watch, manual=True)
        return {"ok": True}

    def get_automation(self):
        def _build():
            return dict(organizing=policy.organizing(self.library),
                        index_chats_only=self.store.get("index_chats_only", False),
                        filter_one_offs=self.store.get("filter_one_offs", False),
                        history_messages=len(self.store.history_sources()), actions=[
                dict(key=action, label=label, **policy.stats(self.library, action))
                for action, label in policy.ACTIONS.items()
            ])

        return self._run(_build)

    def save_automation(self, choices: dict):
        def _do():
            if self.importing:
                raise ValueError("Wait for the import to finish.")
            if not isinstance(choices, dict) or any(type(value) is not bool for value in choices.values()):
                raise ValueError("Choose valid automation settings.")
            options = {k: choices[k] for k in ("index_chats_only", "filter_one_offs")
                       if k in choices and choices[k] != self.store.get(k, False)}
            if options:
                self.jobs.invalidate()
                for key, value in options.items():
                    self.store.set(key, value)
                self._sync_chats()
                self.library.rebuild()
            for action in policy.ACTIONS:
                if action in choices:
                    policy.enable(self.library, action, bool(choices[action]))
            filed = 0
            if "organize" in choices:
                filed = policy.set_organizing(self.library, choices["organize"])
            if filed:
                self._changed_locked()
            else:
                self.jobs.invalidate()
                self.revision += 1
            return dict(ok=True, filed=filed, review_count=self._review_count())

        return self._run(_do)

    def _schedule_model_check(self, model):
        if self.local_ai and not self._stop.is_set() and (not self._model_check or self._model_check.done()):
            self._model_check = self._work_pool.submit(self.preview_model, model)

    def preview_model(self, model):
        if not model_settings.local_name(model):
            raise ValueError("Choose a local Ollama model.")
        placement = f"{model} · Local AI disabled"
        uses_cpu = False
        if self.local_ai:
            try:
                placement, uses_cpu = local_model.model_status(model)
            except local_model.ModelError:
                placement = f"{model} · Ollama status unavailable"

            def update():
                if model == model_settings.Settings.from_store(self.store).model:
                    self.model_status = placement
                    self.model_warning = f"{model} · CPU fallback" if uses_cpu else ""

            self._run(update)
        return dict(model=model, placement=placement, uses_cpu=uses_cpu)

    def get_model(self):
        cfg = self._run(lambda: model_settings.Settings.from_store(self.store))
        models = None
        if self.local_ai:
            try:
                models = local_model.installed_models()
            except local_model.ModelError:
                models = None
        return dict(
            **self.preview_model(cfg.model),
            num_ctx=cfg.num_ctx,
            num_batch=cfg.num_batch,
            temperature=cfg.temperature,
            think=bool(cfg.think),
            models=models,
            local_ai=self.local_ai,
        )

    def save_model(self, payload: dict):
        settings = model_settings.Settings(
            model=str(payload["model"]),
            num_ctx=int(payload["num_ctx"]),
            num_batch=int(payload["num_batch"]),
            temperature=float(payload["temperature"]),
            think=bool(payload.get("think", False)),
        )
        def save():
            settings.save(self.store)
            self.ask_cancel.set()
            self.jobs.invalidate()
            self.jobs.retry()
            self.model_status = self.model_warning = ""

        self._run(save)
        return self.get_model()

    def import_chat(self, path_str: str | None = None):
        if self.importing:
            raise ValueError("An import is already running.")
        chosen = path_str if path_str is not None else _native_dialog(
            "open_file",
            title="Import AI conversations from ChatGPT, Claude or Gemini",
            filetypes=[("AI conversation exports", "*.json *.zip"), ("JSON", "*.json"), ("ZIP", "*.zip")],
        )
        if not chosen:
            return {"cancelled": True}
        if not self._import_lock.acquire(blocking=False):
            raise ValueError("An import is already running.")
        try:
            if self._stop.is_set():
                return {"cancelled": True}
            return self._import_file(Path(chosen))
        finally:
            self._import_lock.release()

    def _import_file(self, chosen):
        def begin():
            self.jobs.invalidate()
            self.importing = True

        self._run(begin)
        try:
            with closing(Store(self.db_path)) as store:
                result = import_conversations(store, Path(chosen))
            return dict(ok=True, result=result)
        finally:
            def _refresh():
                self.importing = False
                self.store.invalidate_index()
                self._sync_chats()
                self.library.rebuild()
                self._changed_locked()

            self._run(_refresh)
            self._last_scan_due = 0.0

    def desktop_poll(self):
        requested = self.search_requested.is_set()
        if requested:
            self.search_requested.clear()
        return dict(search_requested=requested)

    def request_hide(self):
        if not self.tray_available:
            raise ValueError("The Windows notification area is unavailable.")
        self.hide_event.set()
        return dict(ok=True)

    def request_shutdown(self):
        self._shutdown_event.set()
        return {"ok": True}

    def close(self):
        if self._stop.is_set():
            return
        self._stop.set()
        self._watch_cancel.set()
        self.ask_cancel.set()
        self._run(self.jobs.invalidate)
        if self._bg_thread:
            self._bg_thread.join()
        if self._ai_thread:
            # An Ollama call may be blocked on its network timeout. Its claim
            # has been released and its result cannot be applied after stop.
            self._ai_thread.join(timeout=1)
        self._work_pool.shutdown(wait=True, cancel_futures=True)
        try:
            with self._import_lock:
                self._run(self.store.close)
        finally:
            self._db_pool.shutdown(wait=True, cancel_futures=True)


class EngramWebServer:
    """Loopback-only authenticated HTTP server for Engram's web UI."""

    def __init__(self, home: Path, *, local_ai: bool = True, background: bool = True, port: int = 0):
        self.service = EngramService(home, local_ai=local_ai, background=background)
        self.token = secrets.token_urlsafe(24)
        self._server = None
        self._thread = None
        self.port = port

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def url(self) -> str:
        return f"{self.origin}/?token={self.token}"

    def start(self):
        service = self.service
        token = self.token
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, _fmt, *_args):
                return

            def handle(self):
                # Closing the app window can interrupt a pending poll or search.
                try:
                    super().handle()
                except ConnectionError:
                    self.close_connection = True

            def _send(self, code: int, body: bytes, content_type: str):
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, data, code: int = 200):
                self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

            def _origin_ok(self) -> bool:
                origin = self.headers.get("Origin")
                if not origin:
                    return True
                parsed = urlparse(origin)
                return parsed.hostname in ("127.0.0.1", "localhost") and parsed.port == server_ref.port

            def _auth_ok(self) -> bool:
                supplied = self.headers.get("X-Engram-Token", "")
                return bool(supplied) and secrets.compare_digest(supplied, token) and self._origin_ok()

            def _body(self) -> dict:
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0:
                    return {}
                raw = self.rfile.read(min(length, 4_000_000))
                return json.loads(raw.decode("utf-8")) if raw else {}

            def do_GET(self):
                parsed = urlparse(self.path)
                path = parsed.path
                qs = parse_qs(parsed.query)
                if path == "/":
                    supplied = (qs.get("token") or [""])[0]
                    if not secrets.compare_digest(supplied, token):
                        self._send(403, b"Forbidden", "text/plain; charset=utf-8")
                        return
                    html = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
                    html = html.replace("__ENGRAM_TOKEN__", token)
                    if service.get_state()["dark"]:
                        html = html.replace('<html lang="en" translate="no">', '<html lang="en" translate="no" class="dark">', 1)
                    self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
                    return
                if path.startswith("/static/"):
                    rel = path.removeprefix("/static/")
                    target = (WEB_ROOT / rel).resolve()
                    if not target.is_relative_to(WEB_ROOT.resolve()) or not target.is_file():
                        self._send(404, b"Not found", "text/plain; charset=utf-8")
                        return
                    mime, _ = mimetypes.guess_type(target.name)
                    if target.suffix == ".svg":
                        mime = "image/svg+xml"
                    elif target.suffix == ".js":
                        mime = "text/javascript; charset=utf-8"
                    elif target.suffix == ".css":
                        mime = "text/css; charset=utf-8"
                    self._send(200, target.read_bytes(), mime or "application/octet-stream")
                    return
                if not path.startswith("/api/"):
                    self._send(404, b"Not found", "text/plain; charset=utf-8")
                    return
                if not self._auth_ok():
                    self._json({"error": "Unauthorized"}, 403)
                    return
                try:
                    def arg(name, default=""):
                        return (qs.get(name) or [default])[0]

                    if path == "/api/state":
                        self._json(service.get_state())
                    elif path == "/api/dashboard":
                        self._json(service.get_dashboard())
                    elif path == "/api/search":
                        self._json(service.search(
                            query=arg("q"),
                            source=arg("source"),
                            since=arg("since"),
                            until=arg("until"),
                            project_id=arg("project") or None,
                            semantic=arg("semantic") == "1",
                        ))
                    elif path == "/api/conversations":
                        self._json(service.get_conversations(query=arg("q"), provider=arg("provider", ALL_PROVIDERS)))
                    elif path.startswith("/api/thread/"):
                        self._json(service.get_thread(unquote(path.removeprefix("/api/thread/"))))
                    elif path.startswith("/api/evidence/"):
                        self._json(service.get_evidence(unquote(path.removeprefix("/api/evidence/"))))
                    elif path == "/api/review":
                        self._json(service.get_review(optional=arg("optional") == "1"))
                    elif path == "/api/activity":
                        self._json(service.get_activity())
                    elif path == "/api/trial":
                        self._json(service.get_trial())
                    elif path == "/api/projects":
                        self._json(service.get_projects())
                    elif path.startswith("/api/projects/") and path.endswith("/timeline"):
                        pid = unquote(path.removeprefix("/api/projects/").removesuffix("/timeline"))
                        self._json(service.get_timeline(pid))
                    elif path == "/api/connections":
                        self._json(service.get_connections())
                    elif path == "/api/status":
                        self._json(service.get_status(check_model=arg("check_model") == "1"))
                    elif path == "/api/status/ai/failures":
                        self._json(service.get_ai_failures())
                    elif path == "/api/automation":
                        self._json(service.get_automation())
                    elif path == "/api/model":
                        self._json(service.get_model())
                    else:
                        self._json({"error": "Not found"}, 404)
                except (ValueError, KeyError, sqlite3.Error, OSError) as exc:
                    self._json({"error": str(exc)}, 400)

            def do_POST(self):
                parsed = urlparse(self.path)
                path = parsed.path
                if not path.startswith("/api/"):
                    self._send(404, b"Not found", "text/plain; charset=utf-8")
                    return
                if not self._auth_ok():
                    self._json({"error": "Unauthorized"}, 403)
                    return
                try:
                    data = self._body()
                    if path == "/api/theme":
                        self._json(service.set_theme(data.get("dark")))
                    elif path == "/api/search/exclude":
                        self._json(service.exclude_span(data["revision_id"], data["start"], data["end"], data.get("quote")))
                    elif path == "/api/search/remember":
                        self._json(service.remember_span(data["revision_id"], data["start"], data["end"], data.get("quote")))
                    elif path == "/api/search/suggest":
                        self._json(service.suggest_revision(data["revision_id"]))
                    elif path == "/api/search/purge":
                        self._json(service.purge_source(data["source_id"]))
                    elif path == "/api/ask":
                        self._json(service.ask_question(
                            data.get("question", ""),
                            project_id=data.get("project_id"),
                            since=data.get("since", ""),
                            until=data.get("until", ""),
                            history=data.get("history", ()),
                        ))
                    elif path == "/api/ask/cancel":
                        self._json(service.cancel_ask())
                    elif path == "/api/conversations/remember":
                        self._json(service.remember_span(data["revision_id"], data["start"], data["end"], data.get("quote")))
                    elif path == "/api/conversations/history":
                        self._json(service.set_chat_history(data["key"], data["enabled"], data.get("exchange")))
                    elif path == "/api/review/accept":
                        self._json(service.review_accept(
                            data["proposal_id"],
                            edits=data.get("edits"),
                            operation=data.get("operation"),
                            target_id=data.get("target_id"),
                            elapsed=data.get("elapsed"),
                        ))
                    elif path == "/api/review/dismiss":
                        self._json(service.review_dismiss(data["proposal_id"], elapsed=data.get("elapsed")))
                    elif path == "/api/activity/undo_preview":
                        self._json(service.undo_preview(data["seq"]))
                    elif path == "/api/activity/undo":
                        self._json(service.undo_event(data["seq"], cascade=data.get("cascade", False)))
                    elif path == "/api/trial/start":
                        self._json(service.start_trial())
                    elif path == "/api/projects/save":
                        self._json(service.save_project(
                            data["name"],
                            description=data.get("description", ""),
                            aliases=data.get("aliases", ()),
                            status=data.get("status", "active"),
                            project_id=data.get("project_id"),
                        ))
                    elif path == "/api/items/save":
                        self._json(service.save_item(
                            data["title"],
                            kind=data.get("kind", "note"),
                            state=data.get("state", "mentioned"),
                            project_id=data.get("project_id"),
                            item_id=data.get("item_id"),
                            revision_id=data.get("revision_id"),
                            quote=data.get("quote"),
                            tags=data.get("tags", ()),
                        ))
                    elif path == "/api/items/merge":
                        self._json(service.merge_items(data["keep_id"], data["other_id"]))
                    elif path == "/api/items/forget":
                        self._json(service.forget_item(data["item_id"]))
                    elif path == "/api/links/add":
                        self._json(service.add_link(data["source_id"], data["target_id"], data["relation"]))
                    elif path == "/api/links/remove":
                        self._json(service.remove_link(data["link_id"]))
                    elif path == "/api/connections/scan":
                        self._json(service.scan_connections())
                    elif path == "/api/connections/dismiss":
                        self._json(service.dismiss_connection(data["finding_id"]))
                    elif path == "/api/connections/combine":
                        self._json(service.combine_connection(data["finding_id"]))
                    elif path == "/api/status/folders/add":
                        self._json(service.add_folder(data.get("path"), preview=data.get("preview") is True))
                    elif path == "/api/status/folders/remove":
                        self._json(service.remove_folder(data["path"]))
                    elif path == "/api/status/folders/inbox":
                        self._json(service.set_inbox(data["path"]))
                    elif path == "/api/status/exclusions":
                        self._json(service.save_exclusions(data.get("text", "")))
                    elif path == "/api/status/rescan":
                        self._json(service.trigger_rescan())
                    elif path == "/api/status/pause":
                        self._json(service.toggle_pause())
                    elif path == "/api/status/startup":
                        self._json(service.toggle_startup(data.get("enabled", False)))
                    elif path == "/api/status/ai/toggle":
                        self._json(service.toggle_ai())
                    elif path == "/api/status/ai/retry":
                        self._json(service.retry_ai(data.get("revision_id"), data.get("operation")))
                    elif path == "/api/status/reindex":
                        self._json(service.reindex())
                    elif path == "/api/status/history/preview":
                        self._json(service.preview_history(
                            source=data.get("source", ""),
                            project_id=data.get("project_id"),
                            since=data.get("since", ""),
                            until=data.get("until", ""),
                        ))
                    elif path == "/api/status/history/start":
                        self._json(service.start_history(data.get("preview_id")))
                    elif path == "/api/status/history/toggle":
                        self._json(service.toggle_history())
                    elif path == "/api/status/history/cancel":
                        self._json(service.cancel_history())
                    elif path == "/api/status/backup":
                        self._json(service.backup(data.get("path")))
                    elif path == "/api/status/restore":
                        self._json(service.restore(data.get("path"), preview=data.get("preview") is True))
                    elif path == "/api/status/rebuild":
                        self._json(service.rebuild_views(confirm=data.get("confirm") is True))
                    elif path == "/api/status/export":
                        self._json(service.export(data.get("path")))
                    elif path == "/api/status/index_projects":
                        self._json(service.index_projects_once(data.get("path"), preview=data.get("preview") is True))
                    elif path == "/api/watch/choose":
                        self._json(service.choose_watch_folder(data.get("path"), preview=data.get("preview") is True))
                    elif path == "/api/watch/stop":
                        self._json(service.stop_watch())
                    elif path == "/api/watch/check":
                        self._json(service.check_watch_now())
                    elif path == "/api/automation":
                        self._json(service.save_automation(data.get("choices", {})))
                    elif path == "/api/model/refresh":
                        self._json(service.preview_model(data["model"]) if data.get("model") else service.get_model())
                    elif path == "/api/model/save":
                        self._json(service.save_model(data))
                    elif path == "/api/import":
                        self._json(service.import_chat(data.get("path")))
                    elif path == "/api/desktop/poll":
                        self._json(service.desktop_poll())
                    elif path == "/api/hide":
                        self._json(service.request_hide())
                    elif path == "/api/shutdown":
                        self._json(service.request_shutdown())
                    else:
                        self._json({"error": "Not found"}, 404)
                except (ValueError, KeyError, sqlite3.Error, OSError) as exc:
                    self._json({"error": str(exc)}, 400)

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="engram-http")
        self._thread.start()
        return self

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        self.service.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *_exc):
        self.stop()
