"""A read-only overview of current project work."""
from collections import Counter
from datetime import datetime, timezone
from textwrap import shorten
from tkinter import ttk

from . import appearance, timeline, timeline_ui
from .store import sensitive


def _display(text, default="", limit=120):
    if sensitive(text):
        return default
    text = " ".join(text.split())
    return text if len(text) <= limit else shorten(text, limit, placeholder="…")


def _dashboard_rows(library):
    if not library.store.ai_available():
        return [], Counter(), Counter()
    active = {pid: project for pid, project in library.projects.items() if project["status"] == "active"}
    tasks, ideas, latest = Counter(), Counter(), {}
    if not active:
        return [], tasks, ideas

    def record(pid, written):
        if pid not in active or not written:
            return
        stamp = datetime.fromisoformat(written)
        stamp = stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
        if pid not in latest or stamp > latest[pid]:
            latest[pid] = stamp

    for item in library.items.values():
        pid, kind, state = item["project_id"], item["kind"], item["state"]
        if pid in active and library.safe_item(item):
            if kind == "task" and state == "open":
                tasks[pid] += 1
            if kind == "idea" and state in {"suggested", "open", "postponed"}:
                ideas[pid] += 1

    for event in library.events:
        if event["seq"] in library.disabled:
            continue
        data = event["data"]
        for pid, project in data.get("projects", {}).items():
            if project:
                record(pid, event["at"])
        for item in data.get("items", {}).values():
            if item:
                record(item["project_id"], event["at"])

    # Read timestamps in one pass. The selected project's timeline handles preview safety.
    for root, written in library.store.db.execute("""
        WITH references_only AS (
            SELECT s.root, r.written, lower(replace(r.origin, char(92), '/')) AS origin
            FROM sources s JOIN revisions r ON r.source_id = s.id
            WHERE s.root GLOB 'project:*' AND r.speaker = 'reference' AND r.warning = 0
        ), latest_reference AS (
            SELECT root, written, row_number() OVER (
                PARTITION BY root ORDER BY julianday(written) DESC
            ) AS position
            FROM references_only
            WHERE origin LIKE 'git://%' OR origin GLOB '*/readme'
                OR origin GLOB '*/readme.md' OR origin GLOB '*/readme.txt'
                OR origin IN ('readme', 'readme.md', 'readme.txt')
        )
        SELECT root, written FROM latest_reference WHERE position = 1
    """):
        record(root.removeprefix("project:"), written)

    rows = [(pid, _display(project["name"], "Project"), latest.get(pid)) for pid, project in active.items()]
    rows.sort(key=lambda row: row[1].casefold())
    rows.sort(key=lambda row: row[2] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return rows, tasks, ideas


class Dashboard(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(0, 14, 0, 10))
        self.app = app
        self._shown = None

        header = ttk.Frame(self)
        header.pack(fill="x", pady=(0, 12))
        ttk.Label(header, text="Dashboard", style="Title.TLabel").pack(side="left")
        self.manage = ttk.Button(header, text="Project folders…", command=lambda: app.watch.manage())
        self.manage.pack(side="right")

        metrics = ttk.Frame(self, style="Card.TFrame")
        metrics.pack(fill="x", pady=(0, 12))
        self.metrics = []
        for index, title in enumerate(("Active projects", "Open tasks", "Unfinished ideas")):
            column = index * 2
            metrics.columnconfigure(column, weight=1, uniform="metric")
            if index > 0:
                appearance.divider(metrics, orient="vertical").grid(
                    row=0, column=column - 1, sticky="ns", pady=10)
            cell = ttk.Frame(metrics, padding=(16, 10), style="CardInner.TFrame")
            cell.grid(row=0, column=column, sticky="ew")
            value = ttk.Label(cell, text="0", style="Metric.TLabel")
            value.pack(anchor="w")
            ttk.Label(cell, text=title, style="MetricCaption.TLabel").pack(anchor="w", pady=(1, 0))
            self.metrics.append(value)

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1, uniform="project")
        body.columnconfigure(1, weight=1, uniform="project")
        body.rowconfigure(0, weight=1)
        projects = ttk.Frame(body, padding=14, style="Card.TFrame")
        projects.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        projects.columnconfigure(0, weight=1)
        projects.rowconfigure(1, weight=1)
        ttk.Label(projects, text="ACTIVE PROJECTS", style="CardSection.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 8))

        self.projects = ttk.Treeview(projects, columns=("name", "open", "last"),
                                     show="headings", height=5, selectmode="browse")
        self.projects.heading("name", text="Project", anchor="w")
        self.projects.heading("open", text="Open work")
        self.projects.heading("last", text="Last activity", anchor="w")
        self.projects.column("name", width=155, minwidth=85)
        self.projects.column("open", width=86, minwidth=86, anchor="center", stretch=False)
        self.projects.column("last", width=105, minwidth=105, stretch=False)
        scrollbar = ttk.Scrollbar(projects, orient="vertical", command=self.projects.yview)
        self.projects.configure(yscrollcommand=scrollbar.set)
        self.projects.grid(row=1, column=0, sticky="nsew")
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.project_status = ttk.Label(projects, style="CardMuted.TLabel")
        self.project_status.grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.projects.bind("<<TreeviewSelect>>", self._show_selected)
        self.projects.bind("<Return>", self._open_project)
        self.projects.bind("<Double-1>", self._double_click)

        detail = ttk.Frame(body, padding=14, style="Card.TFrame")
        detail.grid(row=0, column=1, sticky="nsew")
        detail.columnconfigure(0, weight=1)
        detail.rowconfigure(5, weight=1)
        self.name = ttk.Label(detail, style="CardHeading.TLabel")
        self.name.grid(row=0, column=0, sticky="w")
        self.summary = ttk.Label(detail, style="CardMuted.TLabel", justify="left", wraplength=360)
        self.summary.grid(row=1, column=0, sticky="ew", pady=(6, 10))
        self.summary.bind("<Configure>", self._wrap_summary)
        appearance.divider(detail).grid(row=2, column=0, sticky="ew", pady=(0, 10))
        self.stale_heading = ttk.Label(detail, text="FORGOTTEN WORK", style="CardSection.TLabel")
        self.stale_heading.grid(row=3, column=0, sticky="w", pady=(0, 6))
        self.stale = ttk.Treeview(detail, columns=("item", "date"), show="", height=3,
                                  selectmode="browse")
        self.stale.column("item", width=220, minwidth=80)
        self.stale.column("date", width=100, minwidth=100, stretch=False)
        self.stale.grid(row=4, column=0, sticky="ew")
        self.stale.bind("<Return>", self._open_work)
        self.stale.bind("<Double-1>", self._double_click_work)
        self.stale_status = ttk.Label(detail, style="CardMuted.TLabel")
        self.stale_status.grid(row=4, column=0, sticky="w")

        actions = ttk.Frame(detail, style="CardInner.TFrame")
        actions.grid(row=6, column=0, sticky="ew", pady=(10, 0))
        self.open_project = ttk.Button(actions, text="Open project", style="Accent.TButton",
                                       command=self._open_project)
        self.open_project.pack(side="left", padx=(0, 8))
        self.open_timeline = ttk.Button(actions, text="Project timeline", command=self._open_timeline)
        self.open_timeline.pack(side="left")

    def refresh(self):
        previous = self._selected()
        rows, tasks, ideas = _dashboard_rows(self.app.library)
        for label, value in zip(self.metrics, (len(rows), sum(tasks.values()), sum(ideas.values()))):
            label.configure(text=f"{value:,}")
        self.projects.delete(*self.projects.get_children())
        for pid, name, stamp in rows:
            self.projects.insert("", "end", iid=pid, values=(
                name, tasks[pid] + ideas[pid], stamp.date().isoformat() if stamp else "—"))
        if rows:
            chosen = previous if previous and self.projects.exists(previous) else rows[0][0]
            self.projects.selection_set(chosen)
            self.projects.focus(chosen)
            self.projects.see(chosen)
        self.project_status.configure(text="Open work includes tasks and ideas." if rows else "No active projects.")
        self._show_selected(force=True)

    def focus_default(self):
        (self.projects if self.projects.get_children() else self.manage).focus_set()

    def _selected(self):
        return next(iter(self.projects.selection()), None)

    def _wrap_summary(self, event):
        width = max(1, event.width)
        if int(self.summary.cget("wraplength")) != width:
            self.summary.configure(wraplength=width)

    def _show_selected(self, _event=None, *, force=False):
        pid = self._selected()
        if not force and self._shown == pid:
            return
        self._shown = pid
        self.stale.delete(*self.stale.get_children())
        self.stale.grid_remove()
        self.stale_heading.grid_remove()
        self.stale_status.grid_remove()
        project = self.app.library.projects.get(pid)
        for button in (self.open_project, self.open_timeline):
            button.state(["!disabled"] if project else ["disabled"])
        if not project:
            self.name.configure(text="Your project overview")
            self.summary.configure(text="Use Project folders to track a folder of projects, or add a project in the Projects tab.")
            return

        self.name.configure(text=_display(project["name"], "Project", 42))
        overview = timeline.overview(self.app.library, pid)
        self.summary.configure(text=_display(overview["summary"], "Project details are unavailable.", 240))
        self.stale_heading.grid()
        stale = overview["stale"]
        if stale:
            for item in stale[:3]:
                self.stale.insert("", "end", iid=item["item_id"], values=(
                    ("Likely complete · " if "Likely complete" in item["label"] else "")
                    + _display(item["text"], "Saved work"), item["written"][:10]))
            self.stale_heading.configure(text=f"FORGOTTEN WORK · {len(stale)}")
            self.stale.grid()
        else:
            self.stale_heading.configure(text="FORGOTTEN WORK")
            self.stale_status.configure(text="No open work inactive for 30 days.")
            self.stale_status.grid()

    def _double_click(self, event):
        pid = self.projects.identify_row(event.y)
        if pid:
            self.projects.selection_set(pid)
            return self._open_project()

    def _double_click_work(self, event):
        item_id = self.stale.identify_row(event.y)
        if item_id:
            self.stale.selection_set(item_id)
            return self._open_work()

    def _open_work(self, _event=None):
        pid, items = self._selected(), self.stale.selection()
        if pid and pid == self._shown and items:
            self.app.open_project(pid, items[0])
        return "break"

    def _open_project(self, _event=None):
        pid = self._selected()
        if pid:
            self.app.open_project(pid)
        return "break"

    def _open_timeline(self):
        pid = self._selected()
        if pid:
            timeline_ui.show_timeline(self.app, pid)
