"""Desktop application. Only the Tk thread changes the store and widgets."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import policy, windows, views
from .library import Library
from .purge import purge
from .organize_ui import Projects, Review
from .recovery import daily_backup
from .scanner import Scanner
from .status import Status
from .store import Store, now

INK, MUTED, PAPER, BLUE = "#192a40", "#576981", "#f3f6f9", "#235dba"


def theme(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    root.option_add("*Font", "{Segoe UI} 10")
    style.configure(".", background=PAPER, foreground=INK, font=("Segoe UI", 10))
    style.configure("Title.TLabel", font=("Segoe UI Semibold", 17))
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("TButton", background="#e3eaf2", padding=(11, 6), borderwidth=0)
    style.map("TButton", background=[("active", "#d6e1ed")])
    style.configure("Accent.TButton", background=BLUE, foreground="white")
    style.map("Accent.TButton", background=[("active", "#174789")])
    style.configure("TNotebook", borderwidth=0, tabmargins=0)
    style.configure("TNotebook.Tab", padding=(20, 10), background=PAPER)
    style.map("TNotebook.Tab", foreground=[("selected", BLUE)], background=[("selected", "white")])
    style.configure("Treeview", background="white", fieldbackground="white", rowheight=32, borderwidth=0)
    style.map("Treeview", background=[("selected", "#dce9fc")], foreground=[("selected", "#153d77")])
    style.configure("Treeview.Heading", background="#e5ebf1", font=("Segoe UI Semibold", 10))
    style.configure("TEntry", padding=6, fieldbackground="white")
    style.configure("TCombobox", padding=5)


class Find(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(5, 15))
        self.app = app
        self.query = tk.StringVar()
        self.entry = ttk.Entry(self, textvariable=self.query, font=("Segoe UI", 15))
        self.entry.pack(fill="x")
        filters = ttk.Frame(self)
        filters.pack(fill="x", pady=9)
        self.source, self.since, self.until = [tk.StringVar() for _ in range(3)]
        for label, var, width in (("Source", self.source, 20), ("From", self.since, 11), ("To", self.until, 11)):
            ttk.Label(filters, text=label, style="Muted.TLabel").pack(side="left", padx=(0, 6))
            ttk.Entry(filters, textvariable=var, width=width).pack(side="left", padx=(0, 12))
        ttk.Label(filters, text="YYYY-MM-DD", style="Muted.TLabel").pack(side="left")
        self.filters = filters
        self.project = ttk.Combobox(filters, state="readonly", width=18)
        self.project.pack(side="right")
        self.project.bind("<<ComboboxSelected>>", self.schedule)
        self.actions = ttk.Frame(self)
        self.actions.pack(side="bottom", fill="x", pady=(8, 0))
        self.summary = ttk.Label(self.actions, style="Muted.TLabel")
        self.summary.pack(side="left")
        self.panes = ttk.Panedwindow(self, orient="horizontal")
        self.panes.pack(fill="both", expand=True)
        left = ttk.Frame(self.panes)
        right = ttk.Frame(self.panes, padding=(14, 0, 0, 0))
        self.panes.add(left, weight=5)
        self.panes.add(right, weight=4)
        self.list = ttk.Treeview(left, columns=("date", "text"), show="headings", selectmode="browse")
        for key, label, width in (("date", "Written", 104), ("text", "Matching passage", 340)):
            self.list.heading(key, text=label, anchor="w")
            self.list.column(key, width=width, stretch=key == "text")
        bar = ttk.Scrollbar(left, command=self.list.yview)
        bar.pack(side="right", fill="y")
        self.list.configure(yscrollcommand=bar.set)
        self.list.pack(fill="both", expand=True)
        self.meta = ttk.Label(right, wraplength=380, style="Muted.TLabel")
        self.meta.pack(fill="x", pady=(0, 8))
        self.preview = ScrolledText(right, width=35, height=8, wrap="word", font=("Segoe UI", 11),
                                    bg="white", fg=INK, relief="flat", padx=14, pady=12, spacing3=6)
        self.preview.pack(fill="both", expand=True)
        self.preview.tag_configure("match", background="#ffebae")
        self.pending = None
        self.ids = None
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

    def refresh(self):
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
        self.ids = {ev["revision_id"] for item in lib.items.values() if item["project_id"] == pid
                    for ev in item["evidence"]} if pid else None
        self.rows = self.app.store.find(self.query.get(), source=self.source.get(), since=self.since.get(),
                                        until=self.until.get(), ids=self.ids)
        self.list.delete(*self.list.get_children())
        for i, row in enumerate(self.rows):
            self.list.insert("", "end", iid=str(i), values=(row["written"][:10] + (" ?" if row["uncertain"] else ""),
                                                          row["passage"][:300]))
        self.summary.config(text=f"{len(self.rows)} passages shown  ·  ? estimated date  ·  Ctrl+L to search")
        if self.rows:
            self.list.selection_set("0")
            self.list.focus("0")
        self.display(self.selected())

    def display(self, row):
        self.preview.config(state="normal")
        self.preview.delete("1.0", "end")
        if row:
            flags = ("  ·  Deleted" if row["deleted"] else "") + ("  ·  Possible secret" if row["warning"] else "")
            self.meta.config(text=f"{row['origin']}\n{row['speaker']}  ·  Captured {row['captured']}{flags}")
            self.preview.insert("1.0", row["body"])
            start = "1.0 + %d chars" % row["offset"]
            self.preview.tag_add("match", start, start + " + %d chars" % len(row["passage"]))
            self.preview.see(start)
        else:
            self.meta.config(text="No matching passages")
            self.preview.insert("1.0", "Choose an inbox in Status to start capturing notes, or adjust the filters.")
        self.preview.config(state="disabled")


class App:
    def __init__(self, root, home, *, tray=False, shell=True):
        self.root, self.home = root, Path(home)
        self.store = Store(self.home / "engram.sqlite")
        self.library = Library(self.store)
        self.problems, self.pending, self.busy = [], 0, False
        self.scanners, self.generation = {}, 0
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.timer = None
        root.title("Engram")
        root.geometry("1120x760")
        root.minsize(990, 690)
        theme(root)
        header = tk.Frame(root, bg=INK, padx=23, pady=10)
        header.pack(fill="x")
        tk.Label(header, text="Engram", font=("Segoe UI Semibold", 17), bg=INK, fg="white").pack(side="left")
        tk.Label(header, text="LOCAL LIBRARY", font=("Segoe UI", 9, "bold"), bg=INK,
                 fg="#a8cafa").pack(side="left", padx=20)
        tk.Button(header, text="Exit", relief="flat", bg=INK, fg="white", command=self.close).pack(side="right")
        self.footer = ttk.Label(root, padding=(22, 7), style="Muted.TLabel")
        self.footer.pack(side="bottom", fill="x")
        self.book = ttk.Notebook(root)
        self.book.pack(fill="both", expand=True, padx=20, pady=(10, 0))
        self.find = Find(self.book, self)
        self.status = Status(self.book, self)
        self.book.add(self.find, text="Search")
        self.review = Review(self.book, self)
        self.projects = Projects(self.book, self)
        self.book.add(self.review, text="Review")
        self.book.add(self.projects, text="Projects")
        self.book.add(self.status, text="Status")
        ttk.Button(self.find.actions, text="File passage…", style="Accent.TButton",
                   command=lambda: self.projects.manual(self.find.selected()) if self.find.selected() else None
                   ).pack(side="right")
        self.hints = tk.BooleanVar(value=self.store.get("hints", False))
        ttk.Checkbutton(self.status.actions, text="Review hints", variable=self.hints,
                        command=self.toggle_hints).pack(side="left", padx=5)
        ttk.Button(self.status.actions, text="Reprocess…", command=self.reprocess).pack(side="left")
        ttk.Button(self.status.actions, text="Rebuild views", command=self.rebuild).pack(side="left", padx=5)
        ttk.Button(self.status.actions, text="Export…", command=self.export).pack(side="left")
        ttk.Button(self.status.actions, text="Import Gemini…", command=self.import_chat).pack(side="left", padx=5)
        ttk.Button(self.status.actions, text="Automation…", command=self.automation).pack(side="left")
        ttk.Button(self.find.actions, text="Purge source…", command=self.purge_selected).pack(side="right", padx=6)
        self.cleanup = None
        if shell:
            try:
                self.cleanup = windows.start_shell(root, self.show, self.close)
            except OSError:
                self.notice("Tray unavailable. Closing the window will exit Engram.")
        root.protocol("WM_DELETE_WINDOW", root.withdraw if self.cleanup else self.close)
        root.bind("<Control-l>", lambda e: self.show())
        root.bind("<Escape>", lambda e: root.withdraw() if self.cleanup else None)
        root.report_callback_exception = self.on_error
        self.refresh()
        if not self.store.get("roots", []):
            self.book.select(self.status)
        if tray and self.cleanup:
            root.withdraw()
        self.timer = root.after(100, self.scan_now)

    def on_error(self, kind, value, tb):
        messagebox.showerror("Engram", f"Operation failed ({kind.__name__}). Check the folder and try again.")

    def notice(self, text):
        self.footer.config(text=text)

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.book.select(self.find)
        self.find.entry.focus_force()
        self.find.entry.selection_range(0, "end")

    def refresh(self):
        self.find.refresh()
        self.status.refresh()
        self.review.refresh()
        self.projects.refresh()
        self.book.tab(self.review, text=f"Review  ({len(self.library.proposals)})")

    def toggle_hints(self):
        self.store.set("hints", self.hints.get())
        self.scan_now()

    def automation(self):
        window = tk.Toplevel(self.root)
        window.title("Selective automation")
        window.transient(self.root)
        window.grab_set()
        body = ttk.Frame(window, padding=20)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Automatic additions", style="Title.TLabel").pack(anchor="w")
        ttk.Label(body, wraplength=490, justify="left", text=(
            "Only explicitly labeled ideas and notes in local files qualify. Each type needs 100 human "
            "reviews with at most two edits or dismissals. Updates, conflicts and other actions remain "
            "manual. With Review hints on, these choices apply to eligible pending and future proposals. "
            "Undo additions in Review → Activity.")).pack(fill="x", pady=12)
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
            self.scan_now()

        ttk.Button(body, text="Save choices", style="Accent.TButton", command=save).pack(anchor="e", pady=(12, 0))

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
        from .gemini import import_gemini
        chosen = filedialog.askopenfilename(title="Choose a local Gemini JSON export",
                                            filetypes=[("JSON files", "*.json")])
        if not chosen:
            return
        try:
            result = import_gemini(self.store, Path(chosen))
        except (OSError, ValueError, sqlite3.Error):
            messagebox.showerror("Import failed", "Could not read this JSON export. Check the file and format.")
            return
        self.refresh()
        self.scan_now()
        title = "Partial import" if result["failures"] or result["skipped"] else "Gemini import"
        messagebox.showinfo(title, f"Added {result['added']}  ·  Already seen {result['duplicates']}\n"
                            f"Skipped {result['skipped']}  ·  Failed {result['failures']}\n"
                            f"Known dates  {result['earliest'] or 'Unknown'} to {result['latest'] or 'Unknown'}\n"
                            f"Uncertain dates  {result['uncertain']}\n\n"
                            "This covers only recognized entries in the selected file.")

    def purge_selected(self):
        row = self.find.selected()
        if not row:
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
        if messagebox.askyesno("Reprocess notes", "Run offline proposal rules again on all saved user notes? "
                               "New suggestions will wait for review."):
            self.library.process(repeat=True)
            self.refresh()

    def evidence(self, revision_id, quote):
        row = next((r for r in self.store.revisions() if r["id"] == revision_id), None)
        if not row or quote not in row["body"]:
            raise ValueError("Evidence unavailable.")
        window = tk.Toplevel(self.root)
        window.title("Stored evidence")
        ttk.Label(window, text=row["origin"], wraplength=640, padding=12).pack(fill="x")
        text = ScrolledText(window, width=76, height=24, wrap="word", padx=14, pady=12)
        text.pack(fill="both", expand=True)
        text.insert("1.0", row["body"])
        start = "1.0 + %d chars" % row["body"].index(quote)
        text.tag_add("quote", start, start + " + %d chars" % len(quote))
        text.tag_configure("quote", background="#ffebae")
        text.see(start)
        text.config(state="disabled")

    def changed(self):
        self.refresh()
        try:
            views.generate(self.home / "Views", self.library.projects, self.library.items,
                           confirm=lambda copies: messagebox.askyesno(
                               "Edited views", "Copies saved in Saved edits. Regenerate the edited pages?\n"
                               + "\n".join(str(p) for p in copies)))
            self.notice(f"Saved  ·  Markdown in {self.home / 'Views'}")
        except (OSError, ValueError) as exc:
            self.notice(f"Database saved. Views need attention. {exc}")

    def rebuild(self):
        self.library.rebuild()
        self.store.rebuild()
        self.changed()

    def reset(self):
        self.generation += 1
        self.library.rebuild()
        self.hints.set(self.store.get("hints", False))
        self.scanners = {}
        self.problems, self.pending = [], 0
        self.refresh()
        self.scan_now()

    def scan_now(self):
        if self.busy:
            return
        if self.timer:
            self.root.after_cancel(self.timer)
        if self.store.get("paused", False):
            self.notice("Paused  ·  Your saved passages remain searchable.")
            self.timer = self.root.after(5000, self.scan_now)
            return
        roots = self.store.get("roots", [])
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
            if self.store.get("roots", []):
                self.store.set("last_scan", now())
            if not windows.on_battery() and not windows.heavy_load():
                if self.store.get("hints", False):
                    processed = self.library.process(limit=20)
                    if policy.run(self.library):
                        self.changed()
                    elif processed:
                        self.review.refresh()
                        self.book.tab(self.review, text=f"Review  ({len(self.library.proposals)})")
                if (self.store.get("last_backup", "")[:10] != now()[:10]
                        and self.store.db.execute("SELECT 1 FROM revisions UNION ALL SELECT 1 FROM events LIMIT 1").fetchone()):
                    daily_backup(self.store, self.home / "backups")
                    self.store.set("last_backup", now())
            self.notice(f"{len(added)} new revisions  ·  {self.pending} settling  ·  "
                        f"{len(self.problems)} issues  ·  Ctrl+Alt+Space for quick search")
        except (OSError, sqlite3.Error, ValueError) as exc:
            self.problems.append(f"Scan or backup failed ({type(exc).__name__})")
            self.notice("Check Status for scan or backup errors.")
        finally:
            self.busy = False
            self.status.refresh()
            self.timer = self.root.after(200 if generation != self.generation else 4500, self.scan_now)

    def close(self):
        if self.timer:
            self.root.after_cancel(self.timer)
        if self.cleanup:
            self.cleanup()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.store.close()
        self.root.destroy()
