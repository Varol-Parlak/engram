"""Source approvals and local capture status."""

from contextlib import closing
from datetime import date, datetime, timezone
import os
from pathlib import Path, PureWindowsPath
import sqlite3
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import appearance, recovery, windows
from .library import Library
from .model_settings import estimate_tokens
from .store import Store, now
from .work_queue import PREFERENCES, WorkQueue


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


def _preview_history(database, privacy, filters):
    with closing(Store.reader(database)) as store:
        if store.ai_epoch() != privacy or not store.ai_available():
            raise ValueError("AI permissions changed. Check Status and preview again.")
        selected, sample, counts = WorkQueue(store).historical(Library(store), **filters)
        tokens = round(sum(estimate_tokens(body) for body in sample) / len(sample) * len(selected)) if sample else 0
        return selected, counts, tokens, len(sample)


class Status(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(0, 10, 0, 8))
        self.app = app
        fonts = appearance.resolve_fonts(self)
        self.roots = None
        self.exclusions = None
        self.problems = None
        self.history_window = None
        self.history_previews = set()
        self.startup = tk.BooleanVar(self)

        self.columnconfigure(0, weight=5, uniform="status")
        self.columnconfigure(1, weight=4, uniform="status")
        self.rowconfigure(1, weight=1, minsize=290)
        ttk.Label(self, text="Sources & status", style="Title.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 8)
        )
        sources = ttk.Frame(self, style="Card.TFrame", padding=(12, 10))
        sources.grid(row=1, column=0, sticky="nsew", padx=(0, 12))
        sources.columnconfigure(0, weight=1)
        sources.rowconfigure(1, weight=1)
        summary = ttk.Frame(self, style="Card.TFrame", padding=(12, 10))
        summary.grid(row=1, column=1, sticky="nsew")
        summary.columnconfigure(0, weight=1)
        summary.rowconfigure(6, weight=1)

        ttk.Label(sources, text="APPROVED FOLDERS", style="CardSection.TLabel").grid(
            row=0, column=0, sticky="w")
        root_list = ttk.Frame(sources, style="CardInner.TFrame")
        root_list.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        self.folders = ttk.Treeview(root_list, columns=("folder",), show="headings", height=3,
                                    selectmode="browse")
        self.folders.heading("folder", text="Folder", anchor="w")
        self.folders.column("folder", width=210)
        self.folders.grid(row=0, column=0, sticky="nsew")
        root_list.columnconfigure(0, weight=1)
        root_list.rowconfigure(0, weight=1)
        scrollbar = ttk.Scrollbar(root_list, orient="vertical", command=self.folders.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.folders.configure(yscrollcommand=scrollbar.set)
        self.folders.bind("<<TreeviewSelect>>", self._folder_selection)
        folder_actions = ttk.Frame(sources, style="CardInner.TFrame")
        folder_actions.grid(row=2, column=0, sticky="ew", pady=(6, 10))
        ttk.Button(folder_actions, text="Add folder…", command=self._add_folder).pack(side="left")
        self.remove = ttk.Button(folder_actions, text="Remove", command=self._remove_folder)
        self.remove.pack(side="left", padx=(4, 0))
        self.inbox = ttk.Button(folder_actions, text="Set as phone inbox", command=self._set_inbox)
        self.inbox.pack(side="left", padx=(4, 0))

        ttk.Label(sources, text="EXCLUSIONS", style="CardSection.TLabel").grid(
            row=3, column=0, sticky="w")
        ttk.Label(sources, text="One relative glob per line, e.g. private/**",
                  style="CardMuted.TLabel").grid(row=4, column=0, sticky="w", pady=(1, 4))
        exclusions = ttk.Frame(sources, style="CardInner.TFrame")
        exclusions.grid(row=5, column=0, sticky="ew")
        exclusion_editor = ttk.Frame(exclusions, style="Panel.TFrame", padding=1)
        exclusion_editor.pack(side="left", fill="x", expand=True)
        self.exclude_text = tk.Text(exclusion_editor, height=3, width=1, wrap="word",
                                    font=fonts["mono_sm"], undo=True, relief="flat",
                                    borderwidth=0, highlightthickness=0, padx=8, pady=5)
        self.exclude_text._engram_framed = True
        self.exclude_text.bind("<FocusIn>", lambda _e: exclusion_editor.configure(style="PanelFocus.TFrame"), add=True)
        self.exclude_text.bind("<FocusOut>", lambda _e: exclusion_editor.configure(style="Panel.TFrame"), add=True)
        self.exclude_text.pack(side="left", fill="x", expand=True)
        scrollbar = ttk.Scrollbar(exclusion_editor, orient="vertical", command=self.exclude_text.yview)
        scrollbar.pack(side="right", fill="y", padx=(0, 1), pady=1)
        self.exclude_text.configure(yscrollcommand=scrollbar.set)
        ttk.Button(exclusions, text="Save", command=self._save_exclusions).pack(
            side="left", padx=(6, 0), anchor="n"
        )

        ttk.Label(summary, text="CAPTURE STATUS", style="CardSection.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 4))
        self.metrics = ttk.Label(summary, style="Card.TLabel", justify="left", anchor="w")
        self.metrics.grid(row=1, column=0, sticky="ew")
        scan_actions = ttk.Frame(summary, style="CardInner.TFrame")
        scan_actions.grid(row=2, column=0, sticky="ew", pady=(7, 4))
        self.rescan = ttk.Button(scan_actions, text="Rescan now", style="Accent.TButton",
                                 command=self._rescan)
        self.rescan.pack(side="left")
        self.pause = ttk.Button(scan_actions, command=self._toggle_pause)
        self.pause.pack(side="left", padx=(5, 0))
        ttk.Checkbutton(summary, text="Launch at Windows sign-in", style="Card.TCheckbutton",
                        variable=self.startup, command=self._toggle_startup).grid(
            row=3, column=0, sticky="w", pady=(0, 8))
        ttk.Label(summary, text="LAST SCAN PROBLEMS", style="CardSection.TLabel").grid(
            row=5, column=0, sticky="w")
        problems = ttk.Frame(summary, style="Panel.TFrame", padding=1)
        problems.grid(row=6, column=0, sticky="nsew", pady=(4, 0))
        self.problem_text = tk.Text(problems, height=3, width=1, wrap="word",
                                    font=fonts["mono_sm"], state="disabled", relief="flat",
                                    borderwidth=0, highlightthickness=0, padx=8, pady=5)
        self.problem_text._engram_framed = True
        self.problem_text.bind("<FocusIn>", lambda _e: problems.configure(style="PanelFocus.TFrame"), add=True)
        self.problem_text.bind("<FocusOut>", lambda _e: problems.configure(style="Panel.TFrame"), add=True)
        self.problem_text.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(problems, orient="vertical", command=self.problem_text.yview)
        scrollbar.pack(side="right", fill="y", padx=(0, 1), pady=1)
        self.problem_text.configure(yscrollcommand=scrollbar.set)

        privacy = ttk.Label(
            self, text="Files must be UTF-8 and available offline. Your sync provider may store a copy. "
                       "Engram’s database and backups contain private text. Use encrypted storage.",
            style="Muted.TLabel", justify="left",
        )
        privacy.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 6))
        self.bind("<Configure>", lambda event: privacy.configure(wraplength=max(1, event.width)))
        self.actions = ttk.Frame(self)
        self.actions.grid(row=3, column=0, columnspan=2, sticky="ew")
        ttk.Button(self.actions, text="Back up…", command=self._backup).pack(side="left")
        self.restore = ttk.Button(self.actions, text="Restore…", command=self._restore)
        self.restore.pack(side="left", padx=(4, 0))

        background = ttk.Frame(self)
        background.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.ai_summary = ttk.Label(background, justify="left", wraplength=930)
        self.ai_summary.pack(fill="x")
        ai_actions = ttk.Frame(background)
        ai_actions.pack(fill="x", pady=(4, 0))
        self.pause_ai = ttk.Button(ai_actions, command=self._toggle_ai)
        self.pause_ai.pack(side="left")
        self.retry_ai = ttk.Button(ai_actions, text="Retry analysis", command=self._retry_ai)
        self.retry_ai.pack(side="left", padx=(4, 0))
        self.history = ttk.Button(ai_actions, text="Analyze older sources…", command=self.open_history)
        self.history.pack(side="left", padx=(4, 0))
        self.resume_history = ttk.Button(ai_actions, command=self._toggle_history)
        self.resume_history.pack(side="left", padx=(4, 0))
        self.cancel_history = ttk.Button(ai_actions, text="Cancel historical pass", command=self._cancel_history)
        self.cancel_history.pack(side="left", padx=(4, 0))

    def refresh(self):
        store = self.app.store
        roots = store.get("roots", [])
        if roots != self.roots:
            selected = self._selected_folder()
            self.folders.delete(*self.folders.get_children())
            self.roots = roots
            for index, root in enumerate(roots):
                label = f"Phone inbox  ·  {root}" if index == 0 else root
                self.folders.insert("", "end", iid=str(index), values=(label,))
            if selected in roots:
                self.folders.selection_set(str(roots.index(selected)))
            self._folder_selection()
        exclusions = store.get("exclusions", [])
        if exclusions != self.exclusions:
            self.exclusions = exclusions
            self.exclude_text.delete("1.0", "end")
            self.exclude_text.insert("1.0", "\n".join(exclusions))
            self.exclude_text.edit_reset()

        paused = store.get("paused", False)
        state = "Paused" if paused else "Scanning…" if self.app.busy else "Ready"
        latest = None
        if roots:
            latest = store.db.execute(
                "SELECT MAX(r.captured) FROM revisions r JOIN sources s ON s.id=r.source_id WHERE s.root=?",
                (roots[0],),
            ).fetchone()[0]
        warnings = store.db.execute("SELECT COUNT(*) FROM revisions WHERE warning=1").fetchone()[0]
        watching = store.get("project_root", "")
        self.metrics.configure(text="\n".join((
            f"Capture   {state}  ·  {self.app.pending} pending",
            f"Last scan   {_utc(store.get('last_scan'))}",
            f"Project check   {_utc(store.get('project_check')) if watching else 'Tracking off'}",
            f"Phone inbox captured   {_utc(latest, 'None yet' if roots else 'Choose a folder')}",
            f"Last backup   {_utc(store.get('last_backup'))}",
            f"Sensitive-text warnings   {warnings}",
        )))
        self.pause.configure(text="Resume capture" if paused else "Pause capture")
        self.rescan.state(["disabled" if paused or not (roots or watching) or self.app.busy else "!disabled"])
        self.restore.state(["disabled" if self.app.busy or self.app.importing else "!disabled"])
        self.startup.set(store.get("startup", False))
        self.refresh_ai()

        problems = tuple(self.app.problems + self.app.watch.problems)
        if problems != self.problems:
            self.problems = problems
            self.problem_text.configure(state="normal")
            self.problem_text.delete("1.0", "end")
            self.problem_text.insert("1.0", "\n".join(problems) or "No problems reported.")
            self.problem_text.configure(state="disabled")

    def refresh_ai(self):
        jobs = getattr(self.app, "jobs", None)
        if jobs is None:
            return
        store = self.app.store
        totals = jobs.queue.totals()
        scan, counts = jobs.queue.rescan_status()
        privacy = store.get("privacy_pause")
        paused = store.get("background_ai_paused", False)
        waiting = totals["pending"] + totals["running"]
        phases = f"Generation  {jobs.generation.state}  ·  Embeddings  {jobs.embedding.state}"
        if privacy:
            phases = str(privacy)
        elif not jobs.enabled:
            phases = "Local AI is disabled in this session."
        detail = f"Analysis  {waiting} pending  ·  {totals['failed']} need retry"
        if paused:
            detail += "  ·  Background AI paused"
        if scan:
            detail += f"\nHistorical pass  {scan[1].title()}  ·  {counts['complete']}/{sum(counts.values())} processed"
        self.ai_summary.configure(text=f"{phases}\n{detail}")
        self.pause_ai.configure(text="Review privacy and resume AI…" if privacy else
                               "Resume background AI" if paused else "Pause background AI")
        self.history.state(["disabled" if privacy or (scan and scan[1] in {"active", "paused"}) else "!disabled"])
        self.retry_ai.state(["!disabled" if totals["failed"] or waiting else "disabled"])
        state = "!disabled" if scan and scan[1] in {"active", "paused"} else "disabled"
        self.resume_history.configure(text="Resume historical pass" if scan and scan[1] == "paused"
                                      else "Pause historical pass")
        self.resume_history.state([state])
        self.cancel_history.state([state])

    def _toggle_ai(self):
        store = self.app.store
        if not store.ai_available():
            if not messagebox.askokcancel("Review restored privacy settings",
                   f"{store.get('privacy_pause')}\n\nReview the library’s exclusions before resuming AI. "
                   "Older backups and external exports can still contain forgotten passages.", parent=self):
                return
            store.resume_ai()
            self.app.privacy_changed()
        else:
            store.set("background_ai_paused", not store.get("background_ai_paused", False))
            self.app.jobs.invalidate()
        self.refresh_ai()

    def _retry_ai(self):
        jobs = self.app.jobs
        problems = jobs.queue.failures()
        if not problems:
            jobs.retry()
            return
        window = tk.Toplevel(self)
        window.title("Analysis failures")
        window.transient(self)
        body = ttk.Frame(window, padding=14)
        body.pack(fill="both", expand=True)
        table = ttk.Treeview(body, columns=("source", "reason"), show="headings", selectmode="browse", height=7)
        for key, label, width in (("source", "Source", 225), ("reason", "Reason", 425)):
            table.heading(key, text=label, anchor="w")
            table.column(key, width=width)
        table.pack(fill="both", expand=True, pady=(0, 8))
        for rid, path, reason, operation in problems:
            label = f"{path} · Preference analysis" if operation == PREFERENCES else path
            table.insert("", "end", iid=f"{operation}:{rid}", values=(label, reason))
        table.selection_set(f"{problems[0][3]}:{problems[0][0]}")

        def retry(selected=False):
            selection = table.selection()
            if selected and not selection:
                return
            if selected:
                operation, revision_id = selection[0].split(":", 1)
                jobs.retry(revision_id, operation)
            else:
                jobs.retry()
            window.destroy()

        ttk.Button(body, text="Retry selected", command=lambda: retry(True)).pack(side="left")
        ttk.Button(body, text="Retry all", command=retry).pack(side="left", padx=5)
        window.bind("<Escape>", lambda _: window.destroy())

    def open_history(self):
        jobs = self.app.jobs
        if not self.app.store.ai_available() or jobs.queue.active_rescan():
            self.app.notice("Check AI access and the current historical pass in Status.")
            return
        if self.history_window and self.history_window.winfo_exists():
            self.history_window.lift()
            return
        window = tk.Toplevel(self)
        self.history_window = window
        window.title("Analyze older sources")
        window.transient(self)
        window.bind("<Escape>", lambda _: window.destroy())
        body = ttk.Frame(window, padding=16)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        project_names = {p["name"]: p["id"] for p in self.app.library.projects.values()}
        source, project, since, until, summary = (tk.StringVar(window) for _ in range(5))
        project.set("All projects")
        for row, (label, value) in enumerate((("Source contains", source), ("Project", project),
                ("From date (YYYY-MM-DD)", since), ("Through date (YYYY-MM-DD)", until))):
            ttk.Label(body, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=3)
            if value is project:
                field = ttk.Combobox(body, textvariable=value, state="readonly",
                                     values=["All projects", *sorted(project_names)])
            else:
                field = ttk.Entry(body, textvariable=value, width=38)
            field.grid(row=row, column=1, sticky="ew", pady=3)
        summary.set("Leave filters empty to preview the eligible library. Suggestions will wait for review.")
        ttk.Label(body, textvariable=summary, wraplength=470, justify="left").grid(
            row=4, column=0, columnspan=2, sticky="ew", pady=9)
        selected = []
        privacy = None
        preview_version = 0

        def preview():
            nonlocal privacy, preview_version
            start, end = since.get().strip(), until.get().strip()
            try:
                if any(date.fromisoformat(value).isoformat() != value for value in (start, end) if value):
                    raise ValueError
                if start and end and start > end:
                    raise ValueError
            except ValueError:
                summary.set("Enter an ordered date range using YYYY-MM-DD.")
                return
            preview_version += 1
            privacy = self.app.store.ai_epoch()
            filters = dict(source=source.get(), project=project_names.get(project.get()), since=start, until=end)
            future = self.app.pool.submit(_preview_history, self.app.store.path, privacy, filters)
            self.history_previews.add(future)
            summary.set("Counting eligible saved revisions…")
            enqueue.state(["disabled"])
            finish_preview(future, preview_version)

        def finish_preview(future, version):
            nonlocal selected
            if future.done():
                self.history_previews.discard(future)
            if not window.winfo_exists() or version != preview_version:
                return
            if not future.done():
                window.after(120, finish_preview, future, version)
                return
            if self.app.store.ai_epoch() != privacy:
                summary.set("AI permissions changed. Check Status and preview again.")
                return
            try:
                selected, counts, tokens, size = future.result()
            except (OSError, sqlite3.Error, ValueError):
                summary.set("Preview could not read the eligible library. Check Status and retry.")
                return
            summary.set(f"{counts['matched']} matched  ·  {counts['eligible']} eligible  ·  "
                        f"{counts['excluded']} excluded  ·  {counts['existing']} already processed or queued.\n"
                        + (f"Estimated {tokens:,} input tokens for stored text, based on {size} local revisions. "
                           "Prompts and responses add tokens." if size else ""))
            enqueue.state(["!disabled" if selected else "disabled"])

        def start():
            if not self.app.store.ai_available() or privacy != self.app.store.ai_epoch():
                summary.set("AI permissions changed. Check Status and preview again before queuing.")
                enqueue.state(["disabled"])
                return
            try:
                jobs.queue.start_rescan(selected)
            except (ValueError, sqlite3.Error) as exc:
                summary.set(str(exc))
                return
            jobs.next_queue_check = 0
            window.destroy()
            self.refresh_ai()

        def stale(*_):
            nonlocal preview_version
            preview_version += 1
            enqueue.state(["disabled"])
            summary.set("Preview the updated filters before starting the historical pass.")

        controls = ttk.Frame(body)
        controls.grid(row=5, column=0, columnspan=2, sticky="e")
        ttk.Button(controls, text="Preview", command=preview).pack(side="left", padx=5)
        enqueue = ttk.Button(controls, text="Start historical pass", command=start, state="disabled")
        enqueue.pack(side="left")
        for value in (source, project, since, until):
            value.trace_add("write", stale)

    def reading_history(self):
        self.history_previews = {future for future in self.history_previews if not future.done()}
        return bool(self.history_previews)

    def invalidate_history(self):
        if self.history_window is not None and self.history_window.winfo_exists():
            self.history_window.destroy()
        self.history_window = None
        self.reading_history()

    def _toggle_history(self):
        jobs = self.app.jobs
        record = jobs.queue.active_rescan()
        if record:
            jobs.queue.control_rescan(record[0], "active" if record[1] == "paused" else "paused")
            jobs.next_queue_check = 0
            self.refresh_ai()

    def _cancel_history(self):
        jobs = self.app.jobs
        record = jobs.queue.active_rescan()
        if record and messagebox.askokcancel("Cancel historical pass",
                 "Cancel remaining work in this historical pass? Processed results stay in Review.", parent=self):
            jobs.queue.control_rescan(record[0], "cancelled")
            self.refresh_ai()

    def _selected_folder(self):
        selected = self.folders.selection()
        return self.roots[int(selected[0])] if selected and self.roots else None

    def _folder_selection(self, _event=None):
        selected = self._selected_folder()
        self.remove.state(["!disabled" if selected else "disabled"])
        self.inbox.state(["!disabled" if selected and selected != self.roots[0] else "disabled"])

    def _add_folder(self):
        chosen = filedialog.askdirectory(parent=self, title="Approve a folder for capture", mustexist=True)
        if not chosen:
            return
        roots = self.app.store.get("roots", [])
        try:
            folder = Path(chosen).resolve(strict=True)
            if not folder.is_dir():
                raise ValueError("Choose a folder.")
            if _overlaps(folder, self.app.home.resolve()):
                raise ValueError("Choose a folder outside Engram’s data directory and its parents.")
            watching = self.app.store.get("project_root", "")
            if watching and _overlaps(folder, Path(watching)):
                raise ValueError("Choose a folder separate from tracked projects.")
            if any(_overlaps(folder, Path(root).resolve()) for root in roots):
                raise ValueError("Choose a folder that does not overlap another approved folder.")
        except (OSError, RuntimeError, ValueError) as error:
            self.app.notice(str(error))
            return
        if messagebox.askokcancel(
            "Approve folder",
            f"Capture local UTF-8 Markdown and text files in this folder and its subfolders?\n\n{folder}",
            parent=self,
        ):
            self._save_setting("roots", [*roots, str(folder)], "Folder approved.")

    def _remove_folder(self):
        folder = self._selected_folder()
        if folder and messagebox.askokcancel(
            "Remove folder",
            f"Stop capturing from this folder? Existing revisions remain in Engram.\n\n{folder}",
            parent=self,
        ):
            roots = self.app.store.get("roots", [])
            self._save_setting("roots", [root for root in roots if root != folder], "Folder removed.")

    def _set_inbox(self):
        folder = self._selected_folder()
        roots = self.app.store.get("roots", [])
        if folder in roots and folder != roots[0]:
            self._save_setting("roots", [folder, *(root for root in roots if root != folder)],
                               "Phone inbox updated.")

    def _save_exclusions(self):
        lines = self.exclude_text.get("1.0", "end-1c").splitlines()
        patterns = list(dict.fromkeys(line.strip().replace("\\", "/") for line in lines if line.strip()))
        for pattern in patterns:
            path = PureWindowsPath(pattern)
            if path.anchor or ".." in path.parts or not path.parts:
                self.app.notice(f"Use a relative glob without parent segments. Check {pattern!r}.")
                return
        self._save_setting("exclusions", patterns, "Exclusions saved.")

    def _save_setting(self, key, value, notice):
        try:
            self.app.store.set(key, value)
        except sqlite3.Error as error:
            self.app.notice(f"Could not save the setting. {error}")
            return
        self.app.reset()
        self.app.notice(notice)

    def _toggle_pause(self):
        paused = not self.app.store.get("paused", False)
        self.app.store.set("paused", paused)
        self.app.notice("Capture paused." if paused else "Capture resumed.")
        if not paused:
            self.app.scan_now()
        self.refresh()

    def _rescan(self):
        self.app.watch.start(manual=True)
        self.app.scan_now()
        self.refresh()

    def _toggle_startup(self):
        enabled = self.startup.get()
        previous = self.app.store.get("startup", False)
        try:
            windows.set_startup(enabled)
            try:
                self.app.store.set("startup", enabled)
            except sqlite3.Error:
                windows.set_startup(previous)
                raise
        except (OSError, ValueError, sqlite3.Error) as error:
            self.startup.set(previous)
            self.app.notice(f"Could not update Windows sign-in. {error}")
            return
        self.app.notice("Launch at sign-in enabled." if enabled else "Launch at sign-in disabled.")

    def _backup(self):
        chosen = filedialog.asksaveasfilename(
            parent=self, title="Create an Engram backup", defaultextension=".sqlite3",
            initialfile=f"engram-backup-{datetime.now():%Y%m%d-%H%M%S}.sqlite3",
            filetypes=[("Engram database", "*.sqlite3"), ("All files", "*")],
        )
        if not chosen:
            return
        dest = Path(chosen)
        store = self.app.store
        try:
            if dest.exists() or dest.is_symlink():
                raise FileExistsError("Choose a new filename. Existing files are kept intact.")
            with TemporaryDirectory(dir=dest.parent) as directory:
                staged = Path(directory) / "backup.sqlite3"
                store.backup(staged)
                # Windows rename fails if another process has created the destination.
                if os.name == "nt":
                    staged.rename(dest)
                else:
                    os.link(staged, dest)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.app.notice(f"Backup failed. {error}")
            return
        try:
            store.set("last_backup", now())
        except sqlite3.Error as error:
            self.app.notice(f"Backup saved. Could not record the backup time. {error}")
        else:
            self.app.notice(f"Backup saved to {dest}")
        self.refresh()

    def _restore(self):
        chosen = filedialog.askopenfilename(
            parent=self, title="Select an Engram backup",
            filetypes=[("Engram database", ("*.sqlite3", "*.db")), ("All files", "*")],
        )
        if not chosen:
            return
        if not messagebox.askokcancel(
            "Restore backup",
            "Replace the current Engram database with this backup? "
            "You will need to approve folders again before capture resumes.",
            parent=self, icon="warning",
        ):
            return
        if self.app.busy or self.app.importing or self.app.reading_library() or self.app.watch.running:
            self.app.notice("Library busy. Pause capture and background AI, then retry after current work finishes.")
            return
        store = self.app.store
        startup = store.get("startup", False)
        try:
            recovery.restore_checked(store, Path(chosen))
        except (OSError, ValueError, sqlite3.Error) as error:
            self.app.notice(f"Restore failed. {error}")
            return
        self.app.reset()
        self.app.changed()
        if startup:
            try:
                windows.set_startup(False)
            except OSError as error:
                self.app.notice(f"Backup restored. Could not remove the Windows sign-in entry. {error}")
                return
        self.app.notice("Backup restored.")
