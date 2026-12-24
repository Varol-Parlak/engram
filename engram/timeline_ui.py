"""Browse a project's summary, saved activity, and forgotten work."""
import tkinter as tk
from tkinter import messagebox, ttk

from . import timeline
from .organize_ui import _enable, _select, _selected, _show, _table, _text


RECENT = "Recent activity"
FORGOTTEN = "Forgotten work"


class _Timeline(tk.Toplevel):
    def __init__(self, app, pid, overview):
        super().__init__(app.root)
        self.app = app
        self.pid = pid
        self.overview = overview
        self.entries = {}
        self.title("Project timeline")
        self.transient(app.root)
        self.geometry("820x580")
        self.minsize(520, 440)
        self.bind("<Escape>", self._close)

        content = ttk.Frame(self, padding=20)
        content.pack(fill="both", expand=True)
        project = app.library.projects.get(pid, {})
        title = ttk.Label(content, text=project.get("name", "Unfiled"), style="Title.TLabel")
        title.pack(fill="x")
        title.bind("<Configure>", lambda event: title.configure(wraplength=max(1, event.width)))

        summary_panel = ttk.Frame(content, style="Card.TFrame", padding=12)
        summary_panel.pack(fill="x", pady=(12, 12))
        ttk.Label(summary_panel, text="PROJECT SUMMARY", style="CardSection.TLabel").pack(anchor="w", pady=(0, 6))
        summary = _text(summary_panel, 4)
        summary.pack(fill="x")
        _show(summary, overview["summary"] or "No summary is available yet.")

        filters = ttk.Frame(content)
        filters.pack(fill="x", pady=(0, 8))
        ttk.Label(filters, text="Show", style="Muted.TLabel").pack(side="left", padx=(0, 8))
        self.filter = ttk.Combobox(filters, state="readonly", values=(RECENT, FORGOTTEN), width=20)
        self.filter.current(0)
        self.filter.pack(side="left")
        self.filter.bind("<<ComboboxSelected>>", self._populate)
        self.status = ttk.Label(filters, style="Muted.TLabel")
        self.status.pack(side="left", padx=(12, 0))

        body = ttk.Panedwindow(content, orient="horizontal")
        activity = ttk.Frame(body, padding=(0, 0, 6, 0))
        body.add(activity, weight=1)
        self.table = _table(activity, (("date", "Date", 92), ("title", "Activity", 175)))
        self.table.bind("<<TreeviewSelect>>", self._preview)
        self.table.bind("<Double-1>", self._double_click)
        self.table.bind("<Return>", self._open_source)

        preview_panel = ttk.Frame(body, style="Card.TFrame", padding=12)
        body.add(preview_panel, weight=1)
        ttk.Label(preview_panel, text="PREVIEW", style="CardSection.TLabel").pack(anchor="w", pady=(0, 6))
        self.preview = _text(preview_panel, 6)
        self.preview.pack(fill="both", expand=True)

        actions = ttk.Frame(content)
        actions.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Button(actions, text="Close", command=self.destroy).pack(side="right")
        self.source = ttk.Button(actions, text="Open source", command=self._open_source, style="Accent.TButton")
        self.source.pack(side="right", padx=(0, 8))
        body.pack(fill="both", expand=True)
        self._populate()
        self.table.focus_set()

    def _close(self, _event):
        self.destroy()
        return "break"

    def _populate(self, _event=None):
        forgotten = self.filter.get() == FORGOTTEN
        rows = self.overview["stale" if forgotten else "entries"]
        self.entries = {str(index): entry for index, entry in enumerate(rows)}
        self.table.delete(*self.table.get_children())
        for key, entry in self.entries.items():
            written = entry["written"] or ""
            label = entry["label"]
            subject = " ".join(entry["text"].split())
            activity = f"{label}  ·  {subject}" if subject and subject != label else label
            self.table.insert("", "end", iid=key, values=(written[:10] or "Undated", activity))
        self.status.configure(text="" if rows else (
            "No forgotten work found." if forgotten else "No saved activity yet."
        ))
        _select(self.table, None)
        self._preview()

    def _entry(self):
        return self.entries.get(_selected(self.table))

    def _preview(self, _event=None):
        entry = self._entry()
        text = ""
        if entry:
            text = entry["label"]
            if entry["text"] and entry["text"] != text:
                text += f"\n\n{entry['text']}"
        _show(self.preview, text)
        self.preview.yview_moveto(0)
        _enable(self.source, bool(entry and (entry["revision_id"] or entry["item_id"])))

    def _double_click(self, event):
        row = self.table.identify_row(event.y)
        if row:
            self.table.selection_set(row)
            return self._open_source()
        return None

    def _open_source(self, _event=None):
        entry = self._entry()
        if not entry:
            return "break"
        if entry["revision_id"]:
            try:
                self.app.evidence(entry["revision_id"], entry.get("quote", entry["text"]) or "")
                return "break"
            except ValueError:
                if not entry["item_id"]:
                    messagebox.showinfo("Project timeline", "This source is no longer available.", parent=self)
        if entry["item_id"]:
            self.destroy()
            self.app.open_project(self.pid, entry["item_id"])
        return "break"


def show_timeline(app, pid):
    """Open the project's timeline and return its window."""
    return _Timeline(app, pid, timeline.overview(app.library, pid))
