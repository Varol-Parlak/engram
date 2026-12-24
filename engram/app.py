"""Desktop application. Only the Tk thread changes the store and widgets."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date
from pathlib import Path
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import appearance, intelligence, policy, windows, views, memory
from .browser_ui import Browser
from .catalog import import_projects
from .conversations import import_conversations
from .dashboard import Dashboard
from .jobs import LocalJobs
from .ask_ui import Ask
from .memory_ui import Memory
from .model_ui import ModelControls
from .project_watch import ProjectWatch
from .threads import thread_label, show_thread
from .library import Library
from .purge import purge
from .organize_ui import Projects, Review
from .recovery import daily_backup
from .scanner import Scanner
from .status import Status
from .store import Store, now

INK = appearance.HEADER


class Find(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(0, 14, 0, 10))
        self.app = app
        fonts = appearance.resolve_fonts(self)
        p = appearance.current_palette(self)
        self.query = tk.StringVar()
        self.entry = ttk.Entry(self, textvariable=self.query, font=fonts["entry_lg"])
        self.entry.pack(fill="x")
        filters = ttk.Frame(self, padding=(0, 10, 0, 10))
        filters.pack(fill="x")
        self.source, self.since, self.until = [tk.StringVar() for _ in range(3)]
        for label, var, width in (("Source", self.source, 20), ("From", self.since, 11), ("To", self.until, 11)):
            ttk.Label(filters, text=label, style="Muted.TLabel").pack(side="left", padx=(0, 6))
            ttk.Entry(filters, textvariable=var, width=width).pack(side="left", padx=(0, 12))
        ttk.Label(filters, text="YYYY-MM-DD", style="Mono.TLabel").pack(side="left")
        self.filters = filters
        self.project = ttk.Combobox(filters, state="readonly", width=18)
        self.project.pack(side="right")
        self.project.bind("<<ComboboxSelected>>", self.schedule)
        self.actions = ttk.Frame(self)
        self.actions.pack(side="bottom", fill="x", pady=(10, 0))
        self.summary = ttk.Label(self.actions, style="Muted.TLabel")
        self.summary.pack(side="left")
        self.panes = ttk.Panedwindow(self, orient="horizontal")
        self.panes.pack(fill="both", expand=True)
        left = ttk.Frame(self.panes)
        right = ttk.Frame(self.panes, padding=(12, 0, 0, 0))
        self.panes.add(left, weight=5)
        self.panes.add(right, weight=4)
        table_frame = ttk.Frame(left)
        table_frame.pack(fill="both", expand=True)
        self.list = ttk.Treeview(table_frame, columns=("date", "text"), show="headings", selectmode="browse")
        for key, label, width in (("date", "Written", 104), ("text", "Matching passage", 340)):
            self.list.heading(key, text=label, anchor="w")
            self.list.column(key, width=width, stretch=key == "text")
        bar = ttk.Scrollbar(table_frame, command=self.list.yview)
        bar.pack(side="right", fill="y")
        self.list.configure(yscrollcommand=bar.set)
        self.list.pack(fill="both", expand=True)
        self.meta = ttk.Label(right, wraplength=380, style="Muted.TLabel")
        self.meta.pack(fill="x", pady=(0, 8))
        privacy = ttk.Frame(right)
        privacy.pack(side="bottom", fill="x", pady=(8, 0))
        self.forget = ttk.Button(privacy, text="Exclude selection from AI…", command=self._exclude)
        self.forget.pack(side="left")
        self.remember = ttk.Button(privacy, text="Remember again…", command=self._remember)
        self.remember.pack(side="right")
        self.preview = appearance.ScrollableText(right, width=35, height=8, wrap="word",
                                                 font=fonts["reading_lg"], padx=16, pady=12,
                                                 spacing2=2, spacing3=6)
        self.preview.pack(fill="both", expand=True)
        self.preview.tag_configure("match", background=p["match"], foreground=p["match_text"])
        self.pending = None
        self.rows = []
        self.list.bind("<<TreeviewSelect>>", lambda e: self.display(self.selected()))
        self.list.bind("<Return>", lambda e: self.preview.focus_set())
        self.entry.bind("<Down>", lambda e: self.list.focus_set())
        self.entry.bind("<Return>", lambda e: self.list.focus_set())
        for var in (self.query, self.source, self.since, self.until):
            var.trace_add("write", self.schedule)

    def schedule(self, *_):
        if self.pending:
            self.after_cancel(self.pending)
        self.pending = self.after(125, self.refresh)

    def selected(self):
        selection = self.list.selection()
        return self.rows[int(selection[0])] if selection else None

    def _selection(self):
        row = self.selected()
        selection = self.preview.tag_ranges("sel")
        if not row or row.get("card") or not selection:
            self.app.notice("Select the exact wording in the source preview first.")
            return
        start = len(self.preview.get("1.0", selection[0]))
        text = self.preview.get(*selection)
        end = start + len(text)
        if not text.strip() or row["body"][start:end] != text:
            self.app.notice("Select text inside the stored source.")
            return
        return row["id"], start, end

    def _exclude(self):
        selection = self._selection()
        if selection and messagebox.askokcancel("Exclude selected text",
                "Exclude this passage and copies from AI and withdraw dependent memories? "
                "The original stays searchable. Older exports and backups may retain copies.", parent=self):
            self.app.store.forget_span(*selection)
            self.app.privacy_changed()
            self.app.notice("Selection excluded from AI. Manual search still includes the original.")

    def _remember(self):
        selection = self._selection()
        if selection and messagebox.askokcancel("Remember again", "Allow this new statement as evidence? "
                "Older copies will stay excluded.", parent=self):
            try:
                self.app.store.remember_span(*selection)
            except ValueError as exc:
                self.app.notice(str(exc))
                return
            self.app.privacy_changed()
            self.app.jobs.ask(selection[0])

    def request_semantic(self):
        q = self.query.get().strip()
        self.app.jobs.query = q if len(q) >= 2 and not q.startswith('"') else None

    def refresh(self, semantic=None):
        self.pending = None
        try:
            for value in (self.since.get(), self.until.get()):
                if value:
                    date.fromisoformat(value)
        except ValueError:
            self.summary.config(text="Use YYYY-MM-DD for dates")
            return
        lib = self.app.library
        names = {p["name"]: k for k, p in lib.projects.items()}
        self.project["values"] = ["All projects", *names]
        if self.project.get() not in names:
            self.project.current(0)
        pid = names.get(self.project.get())
        current = self.selected() if semantic is not None else None
        self.rows = intelligence.search_results(lib, self.query.get(), self.source.get(), self.since.get(),
                                                self.until.get(), pid, semantic or ())
        if semantic is None:
            self.request_semantic()
        self.list.delete(*self.list.get_children())
        choice = "0"
        for i, row in enumerate(self.rows):
            date_label = row["origin"] if row.get("card") else row["written"][:10] + (" ?" if row["uncertain"] else "")
            self.list.insert("", "end", iid=str(i), values=(date_label, " ".join(row["passage"][:300].split())))
            if current and self.list.focus_get() == self.list and (row["id"], row["offset"]) == (current["id"], current["offset"]):
                choice = str(i)
        mode = "Words + vectors" if semantic else "Words"
        self.summary.config(text=f"{len(self.rows)} results  ·  {mode}  ·  ? estimated date")
        if self.rows:
            self.list.selection_set(choice)
            self.list.focus(choice)
            self.list.see(choice)
        self.display(self.selected())

    def display(self, row):
        is_card = bool(row and row.get("card"))
        self.forget.config(state="normal" if row and not is_card else "disabled")
        self.remember.config(state="normal" if row and not is_card
                             and self.app.store.can_remember(row["id"]) else "disabled")
        threaded = bool(row and thread_label(row["origin"]) != row["origin"])
        self.app.file_button.config(state="normal" if row else "disabled",
                                    text="Open project" if is_card else "File passage…")
        self.app.thread_button.config(state="normal" if threaded else "disabled")
        self.app.purge_button.config(state="normal" if row and not is_card else "disabled")
        self.app.ask_button.config(state="normal" if row and not is_card
                                   and row["speaker"] in {"user", "assistant"}
                                   and self.app.store.ai_available()
                                   and self.app.store.ai_body(row["id"]).strip() else "disabled")
        self.preview.config(state="normal")
        self.preview.delete("1.0", "end")
        if is_card:
            self.meta.config(text=f"{row['origin']}  ·  Local library")
            self.preview.insert("1.0", row["body"])
        elif row:
            flags = ("  ·  Deleted" if row["deleted"] else "") + ("  ·  Possible secret" if row["warning"] else "")
            self.meta.config(text=f"{thread_label(row['origin'])[:190]}\n{row['speaker']}  ·  Captured {row['captured']}{flags}")
            self.preview.insert("1.0", row["body"])
            start = "1.0 + %d chars" % row["offset"]
            self.preview.tag_add("match", start, start + " + %d chars" % len(row["passage"]))
            self.preview.see(start)
        else:
            self.meta.config(text="No matching passages")
            self.preview.insert("1.0", "Search your projects, import AI conversations or choose a notes folder in Status.")
        self.preview.config(state="disabled")


class App:
    def __init__(self, root, home, *, tray=False, shell=True, local_ai=None):
        self.root, self.home = root, Path(home)
        self.store = Store(self.home / "engram.sqlite")
        self.library = Library(self.store)
        self.problems, self.pending, self.busy = [], 0, False
        self.scanners, self.generation = {}, 0
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.importing = False
        self.timer = None
        root.title("Engram")
        root.geometry("1120x760")
        root.minsize(990, 690)
        self.dark = self.store.get("dark", False)
        appearance.apply(root, self.dark)
        header = ttk.Frame(root, style="Header.TFrame", padding=(20, 10, 20, 10))
        header.pack(fill="x")
        ttk.Label(header, text="Engram", style="Wordmark.TLabel").pack(side="left")
        ttk.Label(header, text="LOCAL", style="Badge.TLabel").pack(side="left", padx=(10, 0))
        ttk.Button(header, text="Exit", style="Ghost.TButton", command=self.close).pack(side="right")
        self.mode = ttk.Button(header, text="Light mode" if self.dark else "Dark mode",
                               style="Ghost.TButton", command=self.toggle_mode)
        self.mode.pack(side="right", padx=(0, 4))
        ttk.Button(header, text="Shortcuts", style="Ghost.TButton",
                   command=self.shortcuts).pack(side="right", padx=(0, 4))
        self.import_button = ttk.Button(header, text="Import AI conversations", style="Accent.TButton",
                                        command=self.import_chat)
        self.import_button.pack(side="right", padx=(0, 12))
        appearance.divider(root).pack(fill="x")
        bar = ttk.Frame(root, style="Footer.TFrame", padding=(20, 6))
        bar.pack(side="bottom", fill="x")
        appearance.divider(root).pack(side="bottom", fill="x")
        self.index_progress = ttk.Progressbar(bar, length=96, mode="determinate")
        self.index_progress.pack(side="right", padx=(10, 0))
        self.ai_status = ttk.Label(bar, text="Nomic · Waiting for local index", style="Muted.TLabel")
        self.ai_status.pack(side="right")
        self.footer = ttk.Label(bar, width=1, style="Muted.TLabel")
        self.footer.pack(side="left", fill="x", expand=True, padx=(0, 12))
        self.book = ttk.Notebook(root)
        self.watch = ProjectWatch(self)
        self.book.pack(fill="both", expand=True, padx=20, pady=(4, 0))
        self.find = Find(self.book, self)
        self.status = Status(self.book, self)
        self.book.add(self.find, text="Search")
        self.review = Review(self.book, self)
        self.projects = Projects(self.book, self)
        self.book.add(self.review, text="Review")
        self.book.add(self.projects, text="Projects")
        self.book.add(self.status, text="Status")
        self.file_button = ttk.Button(self.find.actions, text="File passage…", style="Accent.TButton",
                                      command=self.open_result)
        self.file_button.pack(side="right")
        self.thread_button = ttk.Button(self.find.actions, text="Conversation",
                command=lambda: show_thread(self.root, self.store, self.find.selected()["id"]))
        self.thread_button.pack(side="right", padx=6)
        self.ask_button = ttk.Button(self.find.actions, text="Suggest for review",
                                     command=lambda: self.jobs.ask(self.find.selected()["id"]))
        self.ask_button.pack(side="right")
        ttk.Button(self.status.actions, text="Rebuild views", command=self.rebuild).pack(side="left", padx=(4, 0))
        ttk.Button(self.status.actions, text="Export…", command=self.export).pack(side="left", padx=(4, 0))
        ttk.Button(self.status.actions, text="Index projects…", command=self.index_projects).pack(side="left", padx=(4, 0))
        ttk.Button(self.status.actions, text="Automation…", command=self.automation).pack(side="left", padx=(4, 0))
        self.purge_button = ttk.Button(self.find.actions, text="Purge source…", command=self.purge_selected)
        self.purge_button.pack(side="right", padx=6)
        self.jobs = LocalJobs(self, enabled=shell if local_ai is None else local_ai)
        self.ask = Ask(self.book, self)
        self.book.insert(1, self.ask, text="Ask Engram")
        self.memory = Memory(self.book, self)
        self.book.insert(self.status, self.memory, text="Connections")
        self.memory_epoch = 0
        self.memory_future = None
        ai_bar = ttk.Frame(self.status)
        ai_bar.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(9, 0))
        self.model_controls = ModelControls(self.status, self)
        self.model_controls.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(7, 0))
        ttk.Label(bar, textvariable=self.model_controls.warning, style="Muted.TLabel").pack(
            side="right", before=self.ai_status, padx=(10, 0))
        self.dashboard = Dashboard(self.book, self)
        self.browser = Browser(self.book, self)
        self.book.insert(0, self.dashboard, text="Dashboard")
        self.book.insert(self.review, self.browser, text="Conversations")
        self.book.enable_traversal()
        self.book.bind("<<NotebookTabChanged>>", self.on_tab_changed, add=True)
        self.targets = (self.dashboard.focus_default, self.find.entry.focus_set, self.ask.entry.focus_set,
                        self.browser.focus_default, self.review.queue.focus_set, self.projects.projects.focus_set,
                        self.memory.scan.focus_set, self.status.folders.focus_set)
        for index in range(len(self.targets)):
            root.bind(f"<Control-Key-{index + 1}>", lambda event, i=index: self.navigate(i))
        root.bind("<F1>", lambda event: self.shortcuts())
        root.bind("<Control-i>", lambda event: self.import_chat())
        root.bind("<Control-Shift-D>", lambda event: self.toggle_mode())
        ttk.Label(ai_bar, textvariable=self.watch.status, style="Muted.TLabel").pack(side="left")
        ttk.Button(ai_bar, text="Retry indexing", command=self.jobs.reindex).pack(side="right")
        self.cleanup = None
        if shell:
            try:
                self.cleanup = windows.start_shell(root, self.show, self.close)
            except OSError:
                self.notice("Tray unavailable. Closing the window will exit Engram.")
        root.protocol("WM_DELETE_WINDOW", root.withdraw if self.cleanup else self.close)
        root.bind("<Control-l>", lambda e: self.show())
        root.bind("<Control-k>", lambda e: self.show_ask())
        root.bind("<Escape>", lambda e: root.withdraw() if self.cleanup else None)
        root.report_callback_exception = self.on_error
        self.refresh()
        if (not self.store.get("roots", []) and not self.library.projects
                and not self.store.db.execute("SELECT 1 FROM revisions LIMIT 1").fetchone()):
            self.book.select(self.status)
        elif self.library.projects:
            self.book.select(self.dashboard)
        if tray and self.cleanup:
            root.withdraw()
        self.timer = root.after(100, self.scan_now)

    def on_error(self, kind, value, tb):
        messagebox.showerror("Engram", f"Operation failed ({kind.__name__}). Check the folder and try again.")

    def notice(self, text):
        self.footer.config(text=text)

    def toggle_mode(self):
        self.dark = not self.dark
        self.store.set("dark", self.dark)
        appearance.apply(self.root, self.dark)
        self.mode.config(text="Light mode" if self.dark else "Dark mode")
        return "break"

    def navigate(self, index):
        self.book.select(index)
        self.root.after_idle(self.targets[index])
        return "break"

    def shortcuts(self):
        window = tk.Toplevel(self.root)
        window.title("Keyboard shortcuts")
        window.transient(self.root)
        window.bind("<Escape>", lambda _: window.destroy())
        body = ttk.Frame(window, padding=24)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Keyboard shortcuts", style="Title.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 14))
        keys = [("Ctrl + Alt + Space", "Quick search from Windows"),
                ("Ctrl + L", "Search your library"), ("Ctrl + K", "Ask Engram"),
                ("Ctrl + I", "Import AI conversations"), ("Ctrl + 1 … 8", "Open a tab by position"),
                ("Ctrl + Tab", "Next tab"), ("Ctrl + Shift + Tab", "Previous tab"),
                ("Ctrl + Shift + D", "Switch light and dark modes"), ("F1", "Show keyboard shortcuts")]
        for row, (key, label) in enumerate(keys, 1):
            ttk.Label(body, text=key, style="Keycap.TLabel").grid(row=row, column=0, sticky="w", padx=(0, 20), pady=4)
            ttk.Label(body, text=label, style="Muted.TLabel").grid(row=row, column=1, sticky="w", pady=4)
        appearance.divider(body).grid(row=len(keys) + 1, column=0, columnspan=2, sticky="ew", pady=(14, 12))
        close = ttk.Button(body, text="Close", style="Accent.TButton", command=window.destroy)
        close.grid(row=len(keys) + 2, column=1, sticky="e")
        close.focus_set()

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.book.select(self.find)
        self.find.entry.focus_force()
        self.find.entry.selection_range(0, "end")

    def refresh_browser(self):
        if self.book.select() == str(self.browser):
            self.browser.refresh()

    def on_tab_changed(self, _event):
        self.refresh_browser()
        if self.book.select() == str(self.status):
            self.model_controls.check()

    def refresh(self):
        self.find.refresh()
        self.ask.refresh()
        self.memory.refresh()
        self.status.refresh()
        self.review.refresh()
        self.projects.refresh()
        self.refresh_browser()
        self.dashboard.refresh()
        self.book.tab(self.review, text=f"Review ({len(self.library.proposals)})")

    def open_result(self):
        row = self.find.selected()
        if not row:
            return
        if not row.get("card"):
            self.projects.manual(row)
            return
        self.open_project(row["project_id"], row["id"][2:] if row["id"].startswith("i:") else None)

    def show_ask(self):
        self.book.select(self.ask)
        self.ask.entry.focus_set()
        return "break"

    def invalidate_memory(self):
        self.memory_epoch += 1
        self.memory.invalidate()

    def scan_memory(self):
        self.memory.begin_scan()
        self.memory_epoch += 1
        self.memory_future = self.pool.submit(memory.analyze, self.store.path)
        self.finish_memory(self.memory_future, self.memory_epoch)

    def reading_library(self):
        # Windows cannot replace the SQLite file while a background reader has it open.
        jobs = self.jobs
        return bool((self.memory_future and not self.memory_future.done()) or
                    (jobs.future and not jobs.future.done()) or self.status.reading_history())

    def finish_memory(self, future, epoch):
        if epoch != self.memory_epoch:
            return
        if not future.done():
            self.root.after(120, self.finish_memory, future, epoch)
            return
        try:
            self.memory.receive(future.result())
        except (sqlite3.Error, ValueError, OSError):
            self.memory.receive([], "Could not read the library. Try again after indexing.")

    def dismiss_finding(self, finding):
        memory.hide(self.library, finding)

    def combine_finding(self, finding):
        key = memory.combine(self.library, finding)
        self.changed()
        self.open_project(None, key)

    def open_citation(self, source, quote):
        rid = source.get("revision_id")
        if rid:
            try:
                self.evidence(rid, quote)
            except ValueError:
                self.notice("This source is no longer available.")
            return
        self.open_project(source.get("project_id"), source.get("item_id"))

    def open_project(self, pid, item_id=None):
        if item_id:
            item = self.library.items.get(item_id)
            if not item:
                self.notice("This item is no longer available.")
                return
            pid = item["project_id"]
        if pid and pid not in self.library.projects:
            self.notice("This project is no longer available.")
            return
        self.book.select(self.projects)
        key = pid or "unfiled:"
        self.projects.projects.selection_set(key)
        self.projects.projects.see(key)
        self.projects._show_project()
        if item_id:
            self.projects.items.selection_set(item_id)
            self.projects.items.see(item_id)

    def index_projects(self):
        chosen = filedialog.askdirectory(title="Choose a parent folder of projects")
        if chosen and messagebox.askokcancel("Index projects",
                "Add one project per subfolder and snapshot each top-level README? "
                "This does not enable folder monitoring or import source code."):
            result = import_projects(self.library, Path(chosen))
            self.changed()
            self.notice(f"{result['created']} new projects  ·  {result['documents']} new README snapshots"
                        f"  ·  {result['skipped']} skipped")

    def automation(self):
        window = tk.Toplevel(self.root)
        window.title("Selective automation")
        window.transient(self.root)
        window.grab_set()
        body = ttk.Frame(window, padding=24)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Automatic changes", style="Title.TLabel").pack(anchor="w")
        ttk.Label(body, wraplength=490, justify="left", style="Muted.TLabel", text=(
            "Each category needs 100 human reviews with at most two edits or dismissals. "
            "Enabled categories can apply eligible changes during background analysis. Historical passes "
            "send suggestions to Review. Undo automatic changes in Review → Activity.")).pack(fill="x", pady=(6, 14))
        choices = {}
        for action, label in policy.ACTIONS.items():
            info = policy.stats(self.library, action)
            choices[action] = tk.BooleanVar(value=info["enabled"])
            control = ttk.Checkbutton(body, text=f"{label}   ·   {info['reviewed']} reviewed, {info['wrong']} changed",
                                      variable=choices[action])
            control.pack(anchor="w", pady=4)
            if not info["eligible"]:
                control.state(["disabled"])

        def save():
            for action, var in choices.items():
                policy.enable(self.library, action, var.get())
            window.destroy()
            self.jobs.invalidate()

        appearance.divider(body).pack(fill="x", pady=(16, 12))
        ttk.Button(body, text="Save choices", style="Accent.TButton", command=save).pack(anchor="e")

    def export(self):
        from .export import export_library
        parent = filedialog.askdirectory(title="Choose a private location outside your inbox")
        if parent:
            try:
                result = export_library(self.library, Path(parent))
            except (ValueError, OSError) as exc:
                messagebox.showerror("Export failed", str(exc))
            else:
                messagebox.showinfo("Export complete", str(result))

    def import_chat(self):
        if self.importing:
            return
        chosen = filedialog.askopenfilename(title="Import AI conversations from ChatGPT, Claude or Gemini",
                                            filetypes=[("AI conversation exports", "*.json *.zip"),
                                                       ("JSON", "*.json"), ("ZIP", "*.zip")])
        if not chosen:
            return
        self.importing = True
        self.import_button.config(state="disabled", text="Importing conversations…")
        self.status.restore.state(["disabled"])
        database = self.store.path

        def capture():
            with closing(Store(database)) as store:
                return import_conversations(store, Path(chosen))

        self.finish_import(self.pool.submit(capture))

    def finish_import(self, future):
        if not future.done():
            self.root.after(100, self.finish_import, future)
            return
        self.importing = False
        self.import_button.config(state="normal", text="Import AI conversations")
        self.store.index = None
        self.jobs.invalidate(capture=True)
        self.invalidate_memory()
        self.refresh()
        self.scan_now()
        try:
            result = future.result()
        except (OSError, ValueError, sqlite3.Error):
            messagebox.showerror("Import interrupted", "Check the file format. Already captured messages are saved.")
            return
        if not result["added"] and not result["duplicates"]:
            messagebox.showwarning("No messages imported",
                "Choose a supported conversation JSON or ZIP file. Check format and size limits in the README.\n"
                f"Skipped {result['skipped']}  ·  Failed {result['failures']}")
            return
        self.book.select(self.find)
        title = "Partial import" if result["failures"] or result["skipped"] else "Conversation import"
        messagebox.showinfo(title, f"{result['format']}  ·  {result['conversations']} identified threads\n"
                            f"Messages added {result['added']}  ·  Already seen {result['duplicates']}\n"
                            f"Skipped {result['skipped']}  ·  Failed {result['failures']}\n"
                            f"Known dates  {result['earliest'] or 'Unknown'} to {result['latest'] or 'Unknown'}\n"
                            f"Uncertain dates  {result['uncertain']}\n\n"
                            "Recognized text is saved locally. Check Status for Nomic indexing progress.")

    def purge_selected(self):
        row = self.find.selected()
        if not row or row.get("card"):
            return
        if self.importing:
            self.notice("Wait for the current import to finish before purging.")
            return
        if not messagebox.askyesno(
            "Permanently remove source",
            f"Remove all stored versions and linked evidence for {row['path']}?\n\n"
            "Items supported only by this source will disappear. This path will be ignored in future scans. "
            "Originals, provider copies, personal edits, exports and older backups may still contain the text. "
            "This cannot be undone.", icon="warning", default="no"):
            return
        try:
            purge(self.library, row["source_id"], self.home / "Views")
        finally:
            self.reset()
        self.notice("Source purged from Engram. Original files were left in place.")

    def reprocess(self):
        self.status.open_history()

    def evidence(self, revision_id, quote):
        row = self.store.db.execute("SELECT body,origin FROM revisions WHERE id=?", (revision_id,)).fetchone()
        if not row or quote not in row["body"]:
            raise ValueError("Evidence unavailable.")
        window = tk.Toplevel(self.root)
        window.title("Stored evidence")
        window.transient(self.root)
        window.bind("<Escape>", lambda _: window.destroy())
        body = ttk.Frame(window, padding=18)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="STORED EVIDENCE", style="Section.TLabel").pack(anchor="w")
        ttk.Label(body, text=row["origin"], style="Mono.TLabel", wraplength=640).pack(anchor="w", pady=(2, 10))
        p = appearance.current_palette(window)
        text = appearance.ScrollableText(body, width=76, height=24, wrap="word", padx=16, pady=14)
        text.pack(fill="both", expand=True)
        text.insert("1.0", row["body"])
        start = "1.0 + %d chars" % row["body"].index(quote)
        text.tag_add("quote", start, start + " + %d chars" % len(quote))
        text.tag_configure("quote", background=p["match"], foreground=p["match_text"])
        text.see(start)
        text.config(state="disabled")

    def changed(self):
        self.invalidate_memory()
        self.jobs.invalidate()
        self.refresh()
        try:
            views.generate_library(self.home / "Views", self.library, confirm=lambda copies: messagebox.askyesno(
                "Edited views", "Copies saved in Saved edits. Regenerate the edited pages?\n"
                + "\n".join(str(p) for p in copies)))
            self.notice(f"Saved  ·  Markdown in {self.home / 'Views'}")
        except (OSError, ValueError) as exc:
            self.notice(f"Database saved. Views need attention. {exc}")

    def rebuild(self):
        self.library.rebuild()
        self.store.rebuild()
        self.changed()

    def privacy_changed(self):
        self.ask.clear()
        self.status.invalidate_history()
        self.store.index = None
        self.library.rebuild()
        self.jobs.invalidate(reset=True)
        self.changed()

    def reset(self):
        self.watch.reset()
        self.status.invalidate_history()
        self.generation += 1
        self.invalidate_memory()
        self.ask.clear()
        self.browser.clear()
        self.library.rebuild()
        self.jobs.invalidate(reset=True)
        self.model_controls.check()
        self.scanners = {}
        self.problems, self.pending = [], 0
        self.refresh()
        self.scan_now()

    def scan_now(self):
        if self.busy:
            return
        if self.timer:
            self.root.after_cancel(self.timer)
        if self.importing:
            self.timer = self.root.after(1000, self.scan_now)
            return
        if self.store.get("paused", False):
            self.notice("Paused  ·  Your saved passages remain searchable.")
            self.timer = self.root.after(5000, self.scan_now)
            return
        roots = self.store.get("roots", [])
        self.watch.start()
        exclusions = self.store.get("exclusions", [])
        jobs = [(r, self.scanners.setdefault(r, Scanner())) for r in roots]
        self.busy = True
        future = self.pool.submit(lambda: [(r, s.scan(Path(r), exclusions)) for r, s in jobs])
        self.finish_scan(future, self.generation)

    def finish_scan(self, future, generation):
        if not future.done():
            self.timer = self.root.after(100, self.finish_scan, future, generation)
            return
        try:
            if generation != self.generation:
                return
            added, self.problems, self.pending = [], [], 0
            before = self.store.db.total_changes
            for folder, scan in future.result():
                added.extend(self.store.reconcile(folder, scan))
                self.problems.extend(scan.problems)
                self.pending += scan.pending
            if self.store.db.total_changes != before:
                self.find.refresh()
            if added:
                self.invalidate_memory()
                self.jobs.invalidate(capture=True)
            if self.store.get("roots", []):
                self.store.set("last_scan", now())
            if not windows.on_battery() and not windows.heavy_load():
                if (self.store.get("last_backup", "")[:10] != now()[:10]
                        and self.store.db.execute("SELECT 1 FROM revisions UNION ALL SELECT 1 FROM events LIMIT 1").fetchone()):
                    daily_backup(self.store, self.home / "backups")
                    self.store.set("last_backup", now())
            self.notice(f"{len(added)} new revisions  ·  {self.pending} settling  ·  "
                        f"{len(self.problems) + len(self.watch.problems)} issues")
        except (OSError, sqlite3.Error, ValueError) as exc:
            self.problems.append(f"Scan or backup failed ({type(exc).__name__})")
            self.notice("Check Status for scan or backup errors.")
        finally:
            self.busy = False
            self.status.refresh()
            self.timer = self.root.after(200 if generation != self.generation else 4500, self.scan_now)

    def close(self):
        self.watch.stop.set()
        self.jobs.close()
        self.model_controls.close()
        if self.timer:
            self.root.after_cancel(self.timer)
        if self.cleanup:
            self.cleanup()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.store.close()
        self.root.destroy()
