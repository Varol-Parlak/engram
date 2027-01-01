"""Local authenticated HTTP + JSON API powering Engram's 4-tab RAG UI."""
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
    model_settings,
    questions,
    recovery,
    windows,
)
from .conversation_catalog import ALL_PROVIDERS, PROVIDERS, _catalog
from .conversations import import_conversations
from .jobs import LocalJobs
from .purge import purge
from .scanner import Scanner
from .store import Store, now
from .threads import _ORIGIN, _PROVIDERS, _title, get_thread, thread_label
from .work_queue import WorkQueue


WEB_ROOT = Path(__file__).resolve().parent / "web_ui"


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


class EngramService:
    """Thread-safe facade owning Engram's SQLite store and background loops."""

    def __init__(self, home: Path, *, local_ai: bool = True, background: bool = True):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.local_ai = local_ai
        self._db_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="engram-db")
        self._work_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="engram-work")
        self._import_lock = threading.Lock()
        self._scan_lock = threading.Lock()
        self._stop = threading.Event()
        self._shutdown_event = threading.Event()
        self.hide_event = threading.Event()
        self.search_requested = threading.Event()
        self.tray_available = False
        self.revision = 0
        self.privacy_revision = 0

        self.notice = "Ready"
        self.problems: list[str] = []
        self.pending_files = 0
        self.busy_scan = False
        self.importing = False
        self.ai_status = "Local AI disabled" if not local_ai else f"{local_model.embed_label()} · Waiting for local index"
        self.index_progress = 0
        self.index_stats = None
        self.index_revision = 0
        self.model_status = ""
        self.model_warning = ""
        self.scanners: dict[str, Scanner] = {}
        self.ask_cancel = threading.Event()
        self._last_scan_due = 0.0
        self._model_check = None
        self._ai_readers = 0

        def _init_db():
            self.store = Store(self.home / "engram.sqlite")
            self.queue = WorkQueue(self.store)
            self.queue.recover()
            self.jobs = LocalJobs(self)
            if self.store.get("filter_one_offs"):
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

    @contextmanager
    def _privacy_edit(self, *, only_if_changed=False):
        # A purge or exclusion can commit before vector cleanup fails.
        # Publish the change even on error, but leave rejected edits alone.
        before = self.store.ai_epoch()
        completed = False
        try:
            yield
            completed = True
        finally:
            if (completed and not only_if_changed) or self.store.ai_epoch() != before:
                self.privacy_revision += 1
                self.revision += 1
                self.ask_cancel.set()
                self.store.invalidate_index()
                self.jobs.invalidate(reset=True)

    def _maintenance_loop(self):
        while not self._stop.wait(1.0):
            now_mono = time.monotonic()
            if now_mono >= self._last_scan_due:
                self._last_scan_due = now_mono + 4.5
                try:
                    self._tick_scan()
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
                before = self.store.db.total_changes
                try:
                    for folder, scan in scans:
                        added.extend(self.store.reconcile(folder, scan))
                        problems.extend(scan.problems)
                        pending += scan.pending
                finally:
                    if self.store.db.total_changes != before:
                        self.revision += 1
                        self.jobs.invalidate(capture=True)
                self.problems = problems
                self.pending_files = pending
                if roots:
                    self.store.set("last_scan", now())
                    self.notice = f"{len(added)} new revisions · {pending} settling · {len(problems)} issues"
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

    # --- State & Theme ---
    def get_state(self):
        def _build():
            revisions_count = self.store.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
            roots = self.store.get("roots", [])
            initial_tab = "status" if not roots and not revisions_count else "ask"
            return dict(
                dark=bool(self.store.get("dark", False)),
                tray_available=self.tray_available,
                revision=self.revision,
                privacy_revision=self.privacy_revision,
                ai_epoch=json.dumps(self.store.ai_epoch()),
                generation_status=self.jobs.generation.state if self.local_ai else "Local AI disabled",
                ai_status=self.ai_status,
                index_progress=self.index_progress,
                index_stats=self.index_stats,
                index_revision=self.index_revision,
                footer_notice=self.notice,
                model_warning=self.model_warning,
                ai_available=self.store.ai_available(),
                privacy_pause=self.store.get("privacy_pause"),
                background_ai_paused=bool(self.store.get("background_ai_paused", False)),
                filter_one_offs=bool(self.store.get("filter_one_offs", False)),
                paused=bool(self.store.get("paused", False)),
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

    @contextmanager
    def _ai_reader(self):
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

    # --- Search ---
    def search(self, query="", source="", since="", until="", semantic=False):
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
            rows = intelligence.search_results(self.store, query, source, since, until, sem_hits)
            results = []
            for row in rows:
                label = thread_label(row["origin"])
                results.append(dict(
                    id=row["id"],
                    source_id=row.get("source_id"),
                    path=row.get("path", ""),
                    origin=row["origin"],
                    thread_label=label[:190],
                    speaker=row.get("speaker", ""),
                    written=(row.get("written") or "")[:10],
                    captured=row.get("captured", ""),
                    uncertain=bool(row.get("uncertain")),
                    deleted=bool(row.get("deleted")),
                    warning=bool(row.get("warning")),
                    body=row["body"],
                    passage=row["passage"],
                    offset=row["offset"],
                    threaded=(label != row["origin"]),
                    can_remember=self.store.can_remember(row["id"]),
                ))
            return dict(results=results, mode="Words + vectors" if sem_hits else "Words")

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
            self.notice = "Passage allowed as new evidence. Older copies remain excluded."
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
                purge(self.store, source_id)
            self.notice = "Source purged from Engram. Original files were left in place."
            return dict(ok=True, notice=self.notice)

        return self._run(_do)

    # --- Ask ---
    def ask_question(self, question: str, since="", until="", history=()):
        self.ask_cancel.set()
        cancel = threading.Event()
        self.ask_cancel = cancel
        hist = [(str(q), str(a)) for q, a in (history or ()) if q is not None and a is not None]
        if not self.local_ai:
            return questions.result("Local AI is disabled in this session. Start Engram with Ollama running.")
        with self._ai_reader():
            response = questions.respond(self.db_path, question, since, until, hist, cancelled=cancel)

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
                changed = chat_history.apply_history(self.store, key=key, enabled=enabled, exchange=exchange)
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

    # --- Status, Capture & Backup ---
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
            contexts = self.queue.context_totals()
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
                inbox_captured=_utc(latest, "None yet" if roots else "Choose a folder"),
                last_backup=_utc(self.store.get("last_backup")),
                warnings=warnings,
                startup=bool(self.store.get("startup", False)),
                problems=list(self.problems),
                ai_available=self.store.ai_available(),
                privacy_pause=privacy,
                background_ai_paused=ai_paused,
                filter_one_offs=bool(self.store.get("filter_one_offs", False)),
                history_messages=len(self.store.history_sources()),
                context_progress=dict(complete=contexts["complete"], total=sum(contexts.values()),
                                      failed=contexts["failed"], scanning=self.jobs.context_cursor != 0),
                ai_failed=contexts["failed"],
                generation_status=self.jobs.generation.state if self.local_ai else "Local AI disabled",
                index_progress=self.index_progress,
                index_stats=self.index_stats,
                ai_status=self.ai_status,
                model_status=self.model_status or (f"{model_cfg.model} · {'Local AI disabled' if not self.local_ai else 'Checking Ollama…'}"),
                model_warning=self.model_warning,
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
            self.scanners.clear()
            self._last_scan_due = 0.0
            return dict(ok=True)

        return self._run(_do)

    def trigger_rescan(self):
        self._last_scan_due = 0.0
        self._work_pool.submit(self._tick_scan)
        return {"ok": True}

    def toggle_pause(self):
        def _do():
            paused = not bool(self.store.get("paused", False))
            self.store.set("paused", paused)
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

    def toggle_filter_one_offs(self):
        def _do():
            if self.importing:
                raise ValueError("Wait for the import to finish.")
            enabled = not bool(self.store.get("filter_one_offs", False))
            self.store.set("filter_one_offs", enabled)
            self._sync_chats(enabled=enabled)
            return dict(filter_one_offs=enabled, history_messages=len(self.store.history_sources()))

        return self._run(_do)

    def get_ai_failures(self):
        def _build():
            return dict(failures=[
                dict(revision_id=rid, path=path, reason=reason, operation=op)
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
            if self.busy_scan or self.importing or self._ai_readers or self.jobs.active:
                raise ValueError("Library busy. Pause capture and background AI, then wait for current work to finish.")
            startup = self.store.get("startup", False)
            recovery.restore_checked(self.store, Path(src))
            self.ask_cancel.set()
            self.privacy_revision += 1
            self.revision += 1
            self.jobs.invalidate(reset=True)
            self.queue.recover()
            self.scanners.clear()
            self.problems = []
            try:
                windows.set_startup(False)
            except OSError:
                self.notice = "Backup restored. Check Windows sign-in launch in Status."
            else:
                self.notice = ("Backup restored. Approve folders and sign-in launch again if needed."
                               if startup else "Backup restored. Approve folders again when ready.")
            return dict(ok=True, notice=self.notice)

        return self._run(_do)

    # --- Model Settings ---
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

    # --- Imports & Desktop Lifecycle ---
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
                self.revision += 1
                self.jobs.invalidate()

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
        self.ask_cancel.set()
        self._run(self.jobs.invalidate)
        if self._bg_thread:
            self._bg_thread.join()
        if self._ai_thread:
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
                    elif path == "/api/search":
                        self._json(service.search(
                            query=arg("q"),
                            source=arg("source"),
                            since=arg("since"),
                            until=arg("until"),
                            semantic=arg("semantic") == "1",
                        ))
                    elif path == "/api/conversations":
                        self._json(service.get_conversations(query=arg("q"), provider=arg("provider", ALL_PROVIDERS)))
                    elif path.startswith("/api/thread/"):
                        self._json(service.get_thread(unquote(path.removeprefix("/api/thread/"))))
                    elif path.startswith("/api/evidence/"):
                        self._json(service.get_evidence(unquote(path.removeprefix("/api/evidence/"))))
                    elif path == "/api/status":
                        self._json(service.get_status(check_model=arg("check_model") == "1"))
                    elif path == "/api/status/ai/failures":
                        self._json(service.get_ai_failures())
                    elif path == "/api/model":
                        self._json(service.get_model())
                    else:
                        self._json({"error": "Not found"}, 404)
                except (KeyError, ValueError, FileNotFoundError, sqlite3.Error, OSError) as exc:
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
                    body = self._body()
                    if path == "/api/theme":
                        self._json(service.set_theme(body.get("dark")))
                    elif path == "/api/search/exclude":
                        self._json(service.exclude_span(body["revision_id"], body["start"], body["end"], body.get("quote")))
                    elif path == "/api/search/remember":
                        self._json(service.remember_span(body["revision_id"], body["start"], body["end"], body.get("quote")))
                    elif path == "/api/search/purge":
                        self._json(service.purge_source(body["source_id"]))
                    elif path == "/api/ask":
                        self._json(service.ask_question(
                            body.get("question", ""),
                            since=body.get("since", ""),
                            until=body.get("until", ""),
                            history=body.get("history", ()),
                        ))
                    elif path == "/api/ask/cancel":
                        self._json(service.cancel_ask())
                    elif path == "/api/conversations/remember":
                        self._json(service.remember_span(body["revision_id"], body["start"], body["end"], body.get("quote")))
                    elif path == "/api/conversations/history":
                        self._json(service.set_chat_history(body.get("key"), body.get("enabled"), body.get("exchange")))
                    elif path == "/api/status/folders/add":
                        self._json(service.add_folder(body.get("path"), preview=bool(body.get("preview"))))
                    elif path == "/api/status/folders/remove":
                        self._json(service.remove_folder(body["path"]))
                    elif path == "/api/status/folders/inbox":
                        self._json(service.set_inbox(body["path"]))
                    elif path == "/api/status/exclusions":
                        self._json(service.save_exclusions(body.get("text", "")))
                    elif path == "/api/status/rescan":
                        self._json(service.trigger_rescan())
                    elif path == "/api/status/pause":
                        self._json(service.toggle_pause())
                    elif path == "/api/status/startup":
                        self._json(service.toggle_startup(bool(body.get("enabled"))))
                    elif path == "/api/status/ai/toggle":
                        self._json(service.toggle_ai())
                    elif path == "/api/status/ai/retry":
                        self._json(service.retry_ai(body.get("revision_id"), body.get("operation")))
                    elif path == "/api/status/reindex":
                        self._json(service.reindex())
                    elif path == "/api/status/filter_one_offs":
                        self._json(service.toggle_filter_one_offs())
                    elif path == "/api/status/backup":
                        self._json(service.backup(body.get("path")))
                    elif path == "/api/status/restore":
                        self._json(service.restore(body.get("path"), preview=bool(body.get("preview"))))
                    elif path == "/api/model/refresh":
                        self._json(service.preview_model(body["model"]))
                    elif path == "/api/model/save":
                        self._json(service.save_model(body))
                    elif path == "/api/import":
                        self._json(service.import_chat(body.get("path")))
                    elif path == "/api/desktop/poll":
                        self._json(service.desktop_poll())
                    elif path == "/api/hide":
                        self._json(service.request_hide())
                    elif path == "/api/shutdown":
                        self._json(service.request_shutdown())
                    else:
                        self._json({"error": "Not found"}, 404)
                except (KeyError, ValueError, FileExistsError, FileNotFoundError, sqlite3.Error, OSError, json.JSONDecodeError) as exc:
                    self._json({"error": str(exc)}, 400)

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="engram-http")
        self._thread.start()
        return self

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread:
            self._thread.join(timeout=2)
        self.service.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *_exc):
        self.stop()
