"""An in-memory question session with passage-level citations."""
from collections import deque
from datetime import date
import tkinter as tk
from tkinter import font, ttk

from .ask_retrieval import HISTORY_LIMIT


class Ask(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(5, 12))
        self.app = app
        self.history = deque(maxlen=HISTORY_LIMIT)
        self.pending = None
        self.turns = 0
        self.project_ids = [None]
        self.passages = {}
        self.link_count = 0
        self.query, self.since, self.until, self.status = (tk.StringVar(self) for _ in range(4))

        header = ttk.Frame(self)
        header.pack(fill="x", pady=(0, 10))
        ttk.Button(header, text="Clear conversation", command=self.clear).pack(side="right", anchor="n")
        ttk.Label(header, text="Ask your library", style="Title.TLabel").pack(anchor="w")
        ttk.Label(header, text="Ask a question about your saved conversations and project notes.",
                  style="Muted.TLabel").pack(anchor="w")

        scope = ttk.Frame(self)
        scope.pack(fill="x", pady=(0, 8))
        ttk.Label(scope, text="Project", style="Muted.TLabel").pack(side="left", padx=(0, 6))
        self.project = ttk.Combobox(scope, width=23, state="readonly")
        self.project.pack(side="left", padx=(0, 14))
        self.project.bind("<<ComboboxSelected>>", self._scope_changed)
        for label, var in (("From", self.since), ("Through", self.until)):
            ttk.Label(scope, text=label, style="Muted.TLabel").pack(side="left", padx=(0, 6))
            ttk.Entry(scope, width=12, textvariable=var).pack(side="left", padx=(0, 12))
            var.trace_add("write", self._scope_changed)
        ttk.Label(scope, text="YYYY-MM-DD", style="Muted.TLabel").pack(side="left")

        composer = ttk.Frame(self)
        composer.pack(fill="x", pady=(0, 6))
        self.entry = ttk.Entry(composer, textvariable=self.query, font=("Segoe UI", 12))
        self.entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.entry.bind("<Return>", self._submit)
        self.send = ttk.Button(composer, text="Ask", command=self._submit, style="Accent.TButton")
        self.send.pack(side="left")
        self.cancel = ttk.Button(composer, text="Cancel", command=self._cancel)
        self.cancel.pack(side="left", padx=(6, 0))

        feedback = ttk.Frame(self)
        feedback.pack(fill="x", pady=(0, 8))
        ttk.Label(feedback, textvariable=self.status, style="Muted.TLabel").pack(side="left")
        self.progress = ttk.Progressbar(feedback, mode="indeterminate", length=86)
        self.progress.pack(side="right")

        panes = ttk.Panedwindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True)
        answer_panel = ttk.Frame(panes)
        passage_panel = ttk.Frame(panes, padding=(12, 0, 0, 0))
        panes.add(answer_panel, weight=3)
        panes.add(passage_panel, weight=2)
        ttk.Label(answer_panel, text="Conversation").pack(anchor="w", pady=(0, 5))
        self.transcript = self._reading_surface(answer_panel, width=47, height=9)
        self.heading_font = font.Font(root=self, font=self.transcript.cget("font"))
        self.heading_font.configure(weight="bold")
        self.transcript.tag_configure("heading", font=self.heading_font, spacing1=7)

        ttk.Label(passage_panel, text="Sources", style="TLabel").pack(anchor="w", pady=(0, 5))
        source_list = ttk.Frame(passage_panel)
        source_list.pack(fill="x")
        self.sources = ttk.Treeview(source_list, show="tree", selectmode="browse", height=3)
        source_scroll = ttk.Scrollbar(source_list, orient="vertical", command=self.sources.yview)
        source_scroll.pack(side="right", fill="y")
        self.sources.configure(yscrollcommand=source_scroll.set)
        self.sources.pack(fill="x", expand=True)
        self.sources.bind("<<TreeviewSelect>>", self._show_passage)
        self.sources.bind("<Double-Button-1>", self._open_selected)
        self.sources.bind("<Return>", self._open_selected)
        self.open_source = ttk.Button(passage_panel, text="Open source", command=self._open_selected)
        self.open_source.pack(side="bottom", anchor="e", pady=(6, 0))
        self.extract = self._reading_surface(passage_panel, width=28, height=4, padding=(0, 6))

        self.query.trace_add("write", self._update_controls)
        self.refresh()
        self._reset()

    def _reading_surface(self, parent, *, width, height, padding=0):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True, pady=padding)
        style = ttk.Style(self)
        colors = {"background": style.lookup("TEntry", "fieldbackground"),
                  "foreground": style.lookup("TLabel", "foreground"),
                  "selectbackground": style.lookup("Treeview", "background", ("selected",)),
                  "selectforeground": style.lookup("Treeview", "foreground", ("selected",))}
        widget = tk.Text(frame, width=width, height=height, wrap="word", relief="flat",
                         padx=12, pady=8, spacing3=3, state="disabled",
                         **{key: value for key, value in colors.items() if value})
        bar = ttk.Scrollbar(frame, orient="vertical", command=widget.yview)
        bar.pack(side="right", fill="y")
        widget.configure(yscrollcommand=bar.set)
        widget.pack(fill="both", expand=True)
        return widget

    def _project_id(self):
        index = self.project.current()
        return self.project_ids[index] if index >= 0 else None

    def refresh(self):
        epoch = self.app.store.ai_epoch()
        if getattr(self, "_epoch", epoch) != epoch:
            self.clear()
        self._epoch = epoch
        selected = self._project_id()
        projects = sorted(self.app.library.projects.items(), key=lambda item: (item[1]["name"].casefold(), item[0]))
        self.project_ids = [None, *(key for key, _ in projects)]
        names = ["All projects"]
        for _, project in projects:
            name = project["name"]
            while name in names:
                name += " (project)"
            names.append(name)
        self.project.configure(values=names)
        self.project.current(self.project_ids.index(selected) if selected in self.project_ids else 0)
        if selected != self._project_id():
            self._scope_changed()

    @staticmethod
    def _replace(widget, value):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", value)
        widget.configure(state="disabled")

    def _busy(self):
        return self.pending is not None

    def _update_controls(self, *_):
        self.send.state(["!disabled" if self.query.get().strip() and not self._busy() else "disabled"])
        self.cancel.state(["!disabled" if self._busy() else "disabled"])
        self.send.configure(text="Ask follow-up" if self.history else "Ask")

    def _reset(self):
        self.history.clear()
        self.turns = 0
        self.pending = None
        self.progress.stop()
        self.passages.clear()
        self.sources.delete(*self.sources.get_children())
        for tag in self.transcript.tag_names():
            if tag.startswith("citation"):
                self.transcript.tag_delete(tag)
        self.link_count = 0
        self.transcript.configure(cursor="xterm")
        self._replace(self.transcript, "Your questions and answers will appear here.\n"
                      "Open a citation to read its source in context.")
        self._show_passage()
        self.status.set("Enter a question to begin.")
        self._update_controls()

    def clear(self):
        self.app.jobs.cancel_question()
        self.query.set("")
        self._reset()

    def _scope_changed(self, *_):
        if self._busy():
            self.app.jobs.cancel_question()
            if not self.query.get().strip():
                self.query.set(self.pending)
        if self._busy() or self.turns:
            self._reset()
            self.status.set("Scope changed. Start a new conversation.")

    def _submit(self, _event=None):
        if self._epoch != self.app.store.ai_epoch():
            self.refresh()
            self.status.set("Evidence changed. Enter a new question.")
            return "break"
        question = self.query.get().strip()
        if self._busy() or not question:
            return "break"
        since, until = self.since.get().strip(), self.until.get().strip()
        try:
            if any(date.fromisoformat(value).isoformat() != value for value in (since, until) if value):
                raise ValueError
        except ValueError:
            self.status.set("Enter dates as YYYY-MM-DD.")
            return "break"
        if since and until and since > until:
            self.status.set("The start date must be on or before the end date.")
            return "break"

        self.pending = question
        self.query.set("")
        self.status.set("Searching your library and preparing an answer…")
        self.progress.start()
        self._update_controls()
        self.app.jobs.question(question, self._project_id(), since, until, list(self.history))
        return "break"

    def _cancel(self):
        if not self._busy():
            return
        self.app.jobs.cancel_question()
        if not self.query.get().strip():
            self.query.set(self.pending)
        self.pending = None
        self.progress.stop()
        self.status.set("Question canceled.")
        self._update_controls()

    def receive(self, result):
        if self._epoch != self.app.store.ai_epoch():
            self.refresh()
            return
        if not self._busy():
            return
        question, self.pending = self.pending, None
        self.progress.stop()
        error = result.get("error")
        if error:
            if result.get("sources"):
                self._display_answer(question, [], result["sources"])
            if not self.query.get().strip():
                self.query.set(question)
            self.status.set(error)
        else:
            self._display_answer(question, result.get("claims", []), result.get("sources", []))
        self._update_controls()

    def _display_answer(self, question, claims, sources):
        self.transcript.configure(state="normal")
        if self.turns:
            self.transcript.insert("end", "\n")
        else:
            self.transcript.delete("1.0", "end")
        self.turns += 1
        start = self.transcript.index("end-1c")
        self.transcript.insert("end", "You\n", "heading")
        self.transcript.insert("end", question + "\n")
        self.transcript.insert("end", "Engram\n", "heading")
        self.passages.clear()
        self.sources.delete(*self.sources.get_children())
        answers = []
        for claim in claims:
            text = claim["text"]
            answers.append(text)
            self.transcript.insert("end", text)
            number = claim["source"]
            if 1 <= number <= len(sources):
                self._add_citation(number, sources[number - 1], claim["quote"])
            self.transcript.insert("end", "\n")
            if claim.get("missing"):
                self.transcript.insert("end", claim["missing"] + "\n")
        if not answers:
            self.transcript.insert("end", "I couldn't find enough evidence to answer this question.\n")
            for number, source in enumerate(sources, 1):
                self._add_passage(number, source, source["text"])
        else:
            self.history.append((question, "\n".join(answers)))
        self.transcript.configure(state="disabled")
        self.transcript.see(start)
        selection = next(iter(self.passages), None)
        if selection:
            self.sources.selection_set(selection)
        self._show_passage()
        self.status.set("Ask a follow-up or open a source." if answers else "Try another question.")

    def _add_passage(self, number, source, quote):
        label = f"[{number}] {source['label']}"
        for item, passage in self.passages.items():
            if passage == (source, quote):
                return item
        item = self.sources.insert("", "end", text=label)
        self.passages[item] = (source, quote)
        return item

    def _add_citation(self, number, source, quote):
        self._add_passage(number, source, quote)
        self.link_count += 1
        tag = f"citation{self.link_count}"
        self.transcript.insert("end", f" [{number}]", tag)
        accent = ttk.Style(self).lookup("Accent.TButton", "background")
        self.transcript.tag_configure(tag, underline=True, **({"foreground": accent} if accent else {}))
        self.transcript.tag_bind(tag, "<Enter>", lambda _event: self.transcript.configure(cursor="hand2"))
        self.transcript.tag_bind(tag, "<Leave>", lambda _event: self.transcript.configure(cursor="xterm"))
        self.transcript.tag_bind(tag, "<Button-1>", lambda _event: self.app.open_citation(source, quote))

    def _selected_passage(self):
        return self.passages.get(next(iter(self.sources.selection()), None))

    def _show_passage(self, _event=None):
        passage = self._selected_passage()
        self.open_source.state(["!disabled" if passage else "disabled"])
        if passage:
            source, quote = passage
            details = " · ".join(source.get(key, "") or "" for key in ("speaker", "written")
                                 if source.get(key))
            body = quote or source["text"]
            self._replace(self.extract, f"{details}\n\n{body}" if details else body)
        else:
            self._replace(self.extract, "Relevant passages will appear here.")

    def _open_selected(self, _event=None):
        passage = self._selected_passage()
        if passage:
            self.app.open_citation(*passage)
