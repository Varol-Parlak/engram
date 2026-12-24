"""Compare saved evidence and act on connections in the desktop library."""
import tkinter as tk
from tkinter import messagebox, ttk

from . import appearance
from .memory import can_combine as _can_combine
from .organize_ui import _enable, _select, _selected, _show, _table


FINDING_TYPES = {
    "repeat": "Repeat",
    "conflict": "Conflict",
    "connection": "Connection",
}
ALL_TYPES = "All types"
START_MESSAGE = "Inspect linked memories and repeated passages across your library."


def _ordered_passages(finding):
    left, right = finding["left"], finding["right"]
    if left.get("written") and right.get("written") and left["written"] > right["written"]:
        return right, left
    return left, right


class _Passage(ttk.Frame):
    def __init__(self, parent, title, app):
        super().__init__(parent, style="Card.TFrame", padding=12)
        self.app = app
        self.fact = None
        ttk.Label(self, text=title.upper(), style="CardSection.TLabel", anchor="w").pack(fill="x", pady=(0, 6))
        self.heading = ttk.Label(self, style="CardHeading.TLabel", anchor="w")
        self.heading.pack(fill="x")
        self.meta = ttk.Label(self, style="CardMuted.TLabel", anchor="w")
        self.meta.pack(fill="x", pady=(2, 8))
        self.open = ttk.Button(self, text="Open source", command=self._open)
        self.open.pack(side="bottom", anchor="w", pady=(8, 0))
        _enable(self.open, False)

        surface = ttk.Frame(self, style="Panel.TFrame", padding=1)
        surface.pack(fill="both", expand=True)
        fonts = appearance.resolve_fonts(self)
        self.text = tk.Text(surface, width=18, height=5, wrap="word", state="disabled",
                            relief="flat", borderwidth=0, highlightthickness=0,
                            font=fonts["reading"], padx=10, pady=8, spacing2=2)
        self.text._engram_framed = True
        self.text.bind("<FocusIn>", lambda _e: surface.configure(style="PanelFocus.TFrame"), add=True)
        self.text.bind("<FocusOut>", lambda _e: surface.configure(style="Panel.TFrame"), add=True)
        bar = ttk.Scrollbar(surface, orient="vertical", command=self.text.yview)
        bar.pack(side="right", fill="y", padx=(0, 1), pady=1)
        self.text.configure(yscrollcommand=bar.set)
        self.text.pack(side="left", fill="both", expand=True)
        self.bind("<Configure>", self._wrap)
        self.text.bind("<<ThemeChanged>>", self._theme)
        self._theme()

    def _wrap(self, event):
        length = max(1, event.width - 26)
        self.heading.configure(wraplength=length)
        self.meta.configure(wraplength=length)

    def _theme(self, _event=None):
        p = appearance.current_palette(self)
        self.text.configure(
            background=p["surface"],
            foreground=p["text"],
            selectbackground=p["selection"],
            selectforeground=p["text"],
        )

    def load(self, fact):
        if fact is self.fact:
            return
        self.fact = fact
        if fact:
            project = self.app.library.projects.get(fact.get("project_id"), {})
            name = project.get("name", "Unfiled")
            written = fact.get("written") or ""
            when = written[:10] or "Undated"
            self.heading.configure(text=fact["label"])
            self.meta.configure(text=f"{when}  ·  {name}")
        else:
            self.heading.configure(text="")
            self.meta.configure(text="")
        _show(self.text, fact["text"] if fact else "")
        self.text.yview_moveto(0)
        _enable(self.open, bool(fact))

    def _open(self):
        if self.fact:
            self.app.open_citation(self.fact, self.fact["text"])


class Memory(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(0, 14, 0, 10))
        self.app = app
        self.findings = {}
        self.status = tk.StringVar(master=self, value=START_MESSAGE)
        self.scanned = False
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        header = ttk.Frame(self)
        header.grid(row=0, column=0, sticky="ew")
        ttk.Label(header, text="Memory", style="Title.TLabel").pack(side="left")
        self.scan = ttk.Button(header, text="Find connections", style="Accent.TButton",
                               command=self.app.scan_memory)
        self.scan.pack(side="right")
        ttk.Label(self, textvariable=self.status, style="Muted.TLabel").grid(
            row=1, column=0, sticky="ew", pady=(4, 9))

        body = ttk.Frame(self)
        body.grid(row=2, column=0, sticky="nsew")
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        results = ttk.Frame(body)
        results.grid(row=0, column=0, sticky="ns", padx=(0, 12))
        filters = ttk.Frame(results)
        filters.pack(fill="x", pady=(0, 6))
        ttk.Label(filters, text="Filter", style="Muted.TLabel").pack(side="left", padx=(0, 6))
        self.filter = ttk.Combobox(filters, width=17, state="readonly",
                                   values=(ALL_TYPES, *FINDING_TYPES.values()))
        self.filter.current(0)
        self.filter.pack(side="left", fill="x", expand=True)
        self.filter.bind("<<ComboboxSelected>>", lambda _event: self._display_results())
        self.results = _table(results, (("type", "Type", 98), ("title", "Finding", 153)))
        self.results.bind("<<TreeviewSelect>>", lambda _event: self._display_finding())

        detail = ttk.Frame(body)
        detail.grid(row=0, column=1, sticky="nsew")
        detail.columnconfigure(0, weight=1)
        detail.rowconfigure(1, weight=1)
        self.reason = ttk.Label(detail, anchor="w", wraplength=450, style="Muted.TLabel")
        self.reason.grid(row=0, column=0, sticky="ew", pady=(0, 7))
        detail.bind("<Configure>", self._wrap_reason)

        comparison = ttk.Frame(detail)
        comparison.grid(row=1, column=0, sticky="nsew")
        comparison.columnconfigure((0, 1), weight=1, uniform="passages")
        comparison.rowconfigure(0, weight=1)
        self.earlier = _Passage(comparison, "Earlier passage", app)
        self.earlier.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        self.later = _Passage(comparison, "Later passage", app)
        self.later.grid(row=0, column=1, sticky="nsew", padx=(5, 0))

        actions = ttk.Frame(detail)
        actions.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.dismiss = ttk.Button(actions, text="Dismiss", command=self._dismiss)
        self.dismiss.pack(side="left")
        self.combine = ttk.Button(actions, text="Combine repeat…", command=self._combine)
        self.combine.pack(side="right")
        self._display_finding()

    def _wrap_reason(self, event):
        self.reason.configure(wraplength=max(1, event.width))

    def begin_scan(self):
        self._clear("Looking for connections…")
        _enable(self.scan, False)

    def refresh(self):
        self._display_finding()

    def invalidate(self):
        had_results = self.scanned or self.scan.instate(["disabled"])
        self._clear("Library changed. Find connections again." if had_results else START_MESSAGE)
        _enable(self.scan, True)

    def _clear(self, status):
        self.findings.clear()
        self.scanned = False
        self.status.set(status)
        self._display_results()

    def receive(self, findings, error=""):
        _enable(self.scan, True)
        if error:
            self._clear(error)
            return
        self.findings = {finding["id"]: finding for finding in findings}
        self.scanned = True
        self._display_results()

    def _display_results(self):
        selected = _selected(self.results)
        self.results.delete(*self.results.get_children())
        category = self.filter.get()
        for key, finding in self.findings.items():
            kind = FINDING_TYPES[finding["kind"]]
            if category not in (ALL_TYPES, kind):
                continue
            _, later = _ordered_passages(finding)
            preview = " ".join(later["text"].split())
            self.results.insert("", "end", iid=key, values=(kind, preview))
        if self.scanned:
            count = len(self.results.get_children())
            if count:
                noun = "finding" if count == 1 else "findings"
                total = len(self.findings)
                self.status.set(f"{count} of {total} findings" if count < total else f"{count} {noun}")
            else:
                self.status.set("No findings match this filter." if self.findings else "No connections found.")
        _select(self.results, selected)
        self._display_finding()

    def _finding(self):
        return self.findings.get(_selected(self.results))

    def _display_finding(self):
        finding = self._finding()
        if finding:
            earlier, later = _ordered_passages(finding)
            note = " Shared evidence belongs to multiple items. Review it in Projects." if (
                earlier.get("ambiguous") or later.get("ambiguous")) else ""
            self.reason.configure(text=finding["reason"] + note)
        else:
            earlier = later = None
            self.reason.configure(text="")
        self.earlier.load(earlier)
        self.later.load(later)
        _enable(self.dismiss, bool(finding))
        _enable(self.combine, _can_combine(finding))

    def _dismiss(self):
        finding = self._finding()
        if finding:
            self.app.dismiss_finding(finding)
            self.findings.pop(finding["id"], None)
            self._display_results()

    def _combine(self):
        finding = self._finding()
        if not _can_combine(finding):
            return
        left, right = finding["left"], finding["right"]
        if left.get("item_id") and right.get("item_id") and left["item_id"] != right["item_id"]:
            prompt = "Merge these two library items, keeping the earlier item's fields and both sets of evidence?"
        elif left.get("item_id") or right.get("item_id"):
            key = left.get("item_id") or right["item_id"]
            title = self.app.library.items[key]["title"]
            prompt = f"Add the new passage as evidence to “{title}” and keep its fields?"
        else:
            prompt = "Create an unfiled suggestion with both quoted passages as evidence?"
        confirmed = messagebox.askyesno("Combine repeat", prompt, parent=self)
        if confirmed and self._finding() is finding:
            self.app.combine_finding(finding)
