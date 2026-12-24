"""Browse locally imported conversations and open their stored evidence."""

from dataclasses import dataclass
import re
import tkinter as tk
from tkinter import messagebox, ttk

from . import appearance
from .threads import _ORIGIN, _PROVIDERS, _title


ALL_PROVIDERS = "All providers"
PROVIDERS = (*_PROVIDERS.values(), "Gemini")
_GEMINI = re.compile(r"gemini://(?:activity/[^/?#]+|[0-9a-f]{64})")


@dataclass
class _Conversation:
    provider: str
    title: str
    turns: list
    content: str
    activity: bool

    def matches(self, provider, terms):
        return ((provider == ALL_PROVIDERS or self.provider == provider)
                and all(term in self.content for term in terms))


def _turn_date(row):
    return "Date uncertain" if row["uncertain"] else row["written"][:10]


def _catalog(store):
    # Load the latest kept revision for each source in one pass. The row order
    # gives a deterministic title when the same conversation was reimported.
    rows = store.db.execute("""
        SELECT r.id, r.source_id, r.origin, r.speaker, r.written, r.uncertain, r.body
        FROM revisions r
        WHERE r.speaker IN ('user', 'assistant')
          AND (r.origin GLOB 'chatgpt://conversation/*' OR r.origin GLOB 'claude://conversation/*'
               OR r.origin GLOB 'messages://conversation/*' OR r.origin GLOB 'gemini://*')
          AND r.rowid = (SELECT MAX(rowid) FROM revisions WHERE source_id = r.source_id)
        ORDER BY r.rowid DESC
    """)
    groups = {}
    for row in rows:
        parsed = _ORIGIN.fullmatch(row["origin"])
        if parsed:
            key = parsed["provider"], parsed["thread"]
            provider, title = _PROVIDERS[key[0]], _title(parsed) if parsed["title"] else ""
            number = int(parsed["turn"])
        elif _GEMINI.fullmatch(row["origin"]):
            key = "gemini", row["source_id"]
            provider, title = "Gemini", " ".join(row["body"].split())[:96]
            number = 1
        else:
            continue
        group = groups.setdefault(key, _Conversation(provider, title, [], "", key[0] == "gemini"))
        group.title = group.title or title
        group.turns.append((number, row))

    for group in groups.values():
        group.title = group.title or "Untitled conversation"
        group.turns.sort(key=lambda turn: turn[0])
        group.content = "\n".join((group.title, group.provider, *(row["body"] for _, row in group.turns))).casefold()
    return dict(sorted(groups.items(), key=lambda pair: max(row["written"] for _, row in pair[1].turns),
                       reverse=True))


class Browser(ttk.Frame):
    """Search imported threads and read their saved turns."""

    def __init__(self, parent, app):
        super().__init__(parent, padding=(0, 12, 0, 10))
        self.app = app
        fonts = appearance.resolve_fonts(self)
        self.query = tk.StringVar(self)
        self.provider = tk.StringVar(self, ALL_PROVIDERS)
        self._pending = None
        self._store_version = None
        self._groups = {}
        self._visible = {}
        self._rendered = None
        self._turns = []

        header = ttk.Frame(self)
        header.pack(fill="x", pady=(0, 10))
        ttk.Label(header, text="Conversations", style="Title.TLabel").pack(side="left")
        ttk.Button(header, text="Import conversations", command=app.import_chat,
                   style="Accent.TButton").pack(side="right")

        controls = ttk.Frame(self)
        controls.pack(fill="x", pady=(0, 8))
        ttk.Label(controls, text="Search", style="Muted.TLabel").pack(side="left", padx=(0, 8))
        self.entry = ttk.Entry(controls, textvariable=self.query)
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", self._focus_results)
        self.entry.bind("<Down>", self._focus_results)
        self.entry.bind("<Escape>", self._clear_query)
        provider_box = ttk.Combobox(controls, textvariable=self.provider, values=(ALL_PROVIDERS, *PROVIDERS),
                                    state="readonly", width=18)
        provider_box.pack(side="left", padx=(8, 0))
        provider_box.bind("<<ComboboxSelected>>", self._apply_filters)
        self.query.trace_add("write", self._schedule_filter)

        body = ttk.Panedwindow(self, orient="horizontal")
        body.pack(fill="both", expand=True)
        left = ttk.Frame(body, padding=(0, 0, 6, 0))
        body.add(left, weight=1)
        self.count = ttk.Label(left, style="Muted.TLabel")
        self.count.pack(fill="x", pady=(0, 5))
        list_panel = ttk.Frame(left)
        list_panel.pack(fill="both", expand=True)
        self.table = ttk.Treeview(list_panel, columns=("title", "provider"), show="headings",
                                  selectmode="browse", height=8)
        self.table.heading("title", text="Conversation", anchor="w")
        self.table.heading("provider", text="Provider", anchor="w")
        self.table.column("title", width=185, minwidth=100)
        self.table.column("provider", width=125, minwidth=96, stretch=False)
        list_bar = ttk.Scrollbar(list_panel, command=self.table.yview)
        list_bar.pack(side="right", fill="y")
        self.table.configure(yscrollcommand=list_bar.set)
        self.table.pack(side="left", fill="both", expand=True)
        self.table.bind("<<TreeviewSelect>>", self._preview)
        self.table.bind("<Return>", self._focus_turns)

        right = ttk.Frame(body, padding=(6, 0, 0, 0))
        body.add(right, weight=3)
        self.title = ttk.Label(right, style="Heading.TLabel")
        self.title.pack(fill="x")
        self.title.bind("<Configure>", lambda event: self.title.configure(wraplength=max(1, event.width)))
        self.details = ttk.Label(right, style="Muted.TLabel")
        self.details.pack(fill="x", pady=(2, 6))

        actions = ttk.Frame(right)
        actions.pack(side="bottom", fill="x", pady=(8, 0))
        self.turn_picker = ttk.Combobox(actions, state="disabled", width=20)
        self.turn_picker.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.turn_picker.bind("<<ComboboxSelected>>", self._show_turn)
        self.turn_picker.bind("<Return>", self._open_source)
        self.open = ttk.Button(actions, text="Open source", command=self._open_source, state="disabled")
        self.open.pack(side="right")
        self.remember = ttk.Button(actions, text="Remember again", command=self._remember_passage, state="disabled")
        self.remember.pack(side="right", padx=(0, 8))

        transcript_panel = ttk.Frame(right, style="Panel.TFrame", padding=1)
        transcript_panel.pack(fill="both", expand=True)
        self.transcript = tk.Text(transcript_panel, wrap="word", relief="flat", borderwidth=0,
                                  highlightthickness=0, width=38, height=8, padx=16, pady=12,
                                  spacing2=2, state="disabled", font=fonts["reading"])
        self.transcript._engram_framed = True
        self.transcript.bind("<FocusIn>", lambda _e: transcript_panel.configure(style="PanelFocus.TFrame"), add=True)
        self.transcript.bind("<FocusOut>", lambda _e: transcript_panel.configure(style="Panel.TFrame"), add=True)
        bar = ttk.Scrollbar(transcript_panel, command=self.transcript.yview)
        bar.pack(side="right", fill="y", padx=(0, 1), pady=1)
        self.transcript.configure(yscrollcommand=bar.set)
        self.transcript.pack(side="left", fill="both", expand=True)
        self.transcript.tag_configure("role", font=fonts["ui_semibold"], spacing1=10, spacing3=4)
        self.transcript.tag_configure("message", spacing3=6)
        self.transcript.tag_configure("source", underline=True, spacing3=14)
        self.transcript.tag_configure("empty", spacing1=8)
        self.transcript.tag_bind("source", "<Enter>", lambda _event: self.transcript.configure(cursor="hand2"))
        self.transcript.tag_bind("source", "<Leave>", lambda _event: self.transcript.configure(cursor="xterm"))
        self.transcript.tag_bind("source", "<ButtonRelease-1>", self._click_source)
        self.transcript.bind("<<ThemeChanged>>", self._sync_theme)
        for widget in (self.table, self.turn_picker, self.transcript):
            widget.bind("<Control-f>", self.focus_default)
        self.bind("<Destroy>", self._cancel_filter)
        self._sync_theme()
        self.refresh()

    def _sync_theme(self, _event=None):
        p = appearance.current_palette(self)
        self.transcript.configure(
            background=p["surface"],
            foreground=p["text"],
            insertbackground=p["text"],
            selectbackground=p["selection"],
            selectforeground=p["text"],
        )
        self.transcript.tag_configure("role", foreground=p["text"])
        self.transcript.tag_configure("source", foreground=p["link"])
        self.transcript.tag_configure("empty", foreground=p["muted"])

    def clear(self):
        self._store_version = None
        self._groups = {}
        self._apply_filters()

    def refresh(self):
        db = self.app.store.db
        version = db, db.total_changes, db.execute("PRAGMA data_version").fetchone()[0]
        if self._store_version == version:
            return
        self._groups = _catalog(self.app.store)
        self._store_version = version
        self._apply_filters()

    def focus_default(self, _event=None):
        self.entry.focus_set()
        self.entry.selection_range(0, "end")
        return "break"

    def _cancel_filter(self, _event=None):
        if self._pending is not None:
            self.after_cancel(self._pending)
            self._pending = None

    def _schedule_filter(self, *_args):
        self._cancel_filter()
        self._pending = self.after(130, self._apply_filters)

    def _clear_query(self, _event):
        self.query.set("")
        return "break"

    def _selected(self):
        selection = self.table.selection()
        return self._visible.get(selection[0]) if selection else None

    def _apply_filters(self, _event=None):
        self._cancel_filter()
        selected = self._selected()
        terms = self.query.get().casefold().split()
        provider = self.provider.get()
        matches = [key for key, group in self._groups.items() if group.matches(provider, terms)]
        self.table.delete(*self.table.get_children())
        self._visible = {}
        selected_iid = None
        for index, key in enumerate(matches):
            group = self._groups[key]
            iid = str(index)
            self._visible[iid] = key
            self.table.insert("", "end", iid=iid, values=(group.title, group.provider))
            if key == selected:
                selected_iid = iid
        if matches:
            iid = selected_iid or "0"
            self.table.selection_set(iid)
            self.table.focus(iid)
            self.table.see(iid)
        label = "result" if len(matches) == 1 else "results"
        self.count.configure(text=f"{len(matches):,} {label}")
        self._preview()

    def _focus_results(self, _event):
        if self._pending is not None:
            self._apply_filters()
        self.table.focus_set()
        return "break"

    def _focus_turns(self, _event):
        if self._turns:
            self.turn_picker.focus_set()
        return "break"

    def _preview(self, _event=None):
        key = self._selected()
        group = self._groups.get(key)
        turns = group.turns if group else []
        state = key, bool(self._groups), tuple(row["id"] for _, row in turns)
        if state == self._rendered:
            return
        self._rendered = state
        self._turns = turns
        text = self.transcript
        text.configure(state="normal")
        text.delete("1.0", "end")
        for mark in text.mark_names():
            if mark.startswith(("turn_", "message_")):
                text.mark_unset(mark)
        choices = []
        if group:
            title = group.title if len(group.title) < 160 else group.title[:159] + "…"
            size = len(self._turns)
            summary = f"{size} {'turn' if size == 1 else 'turns'}"
            if group.activity:
                summary = "Standalone prompt" if self._turns[0][1]["speaker"] == "user" else "Standalone reply"
            self.title.configure(text=title)
            self.details.configure(text=f"{group.provider}  ·  {summary}")
            for index, (number, row) in enumerate(self._turns):
                role = "You" if row["speaker"] == "user" else "Assistant"
                label = f"Turn {number}  ·  {role}"
                choices.append(label)
                mark = f"turn_{index}"
                text.mark_set(mark, "end-1c")
                text.mark_gravity(mark, "left")
                text.insert("end", f"{role}  ·  Turn {number}  ·  {_turn_date(row)}\n", ("role",))
                text.mark_set(f"message_start_{index}", "end-1c")
                text.mark_gravity(f"message_start_{index}", "left")
                text.insert("end", row["body"], ("message",))
                text.mark_set(f"message_end_{index}", "end-1c")
                text.mark_gravity(f"message_end_{index}", "left")
                text.insert("end", "\n", ("message",))
                text.insert("end", "Open source", ("source", mark))
                text.insert("end", "\n", ("source",))
        else:
            title = "No matching conversations" if self._groups else "No conversations yet"
            hint = ("Try another search or provider." if self._groups else
                    "Import a conversation export to browse saved messages here.")
            self.title.configure(text=title)
            self.details.configure(text="")
            text.insert("1.0", hint, ("empty",))

        text.tag_raise("sel")
        text.configure(state="disabled")
        text.yview_moveto(0)
        self.turn_picker.configure(values=choices, state="readonly" if choices else "disabled")
        self.open.configure(state="normal" if choices else "disabled")
        if choices:
            self.turn_picker.current(0)
        else:
            self.turn_picker.set("")
        self._remember_state()

    def _show_turn(self, _event):
        self.transcript.yview(f"turn_{self.turn_picker.current()}")
        self._remember_state()

    def _remember_state(self):
        index = self.turn_picker.current()
        allowed = False
        if 0 <= index < len(self._turns):
            row = self._turns[index][1]
            allowed = self.app.store.can_remember(row["id"])
        self.remember.configure(state="normal" if allowed else "disabled")

    def _remember_passage(self):
        index = self.turn_picker.current()
        if not 0 <= index < len(self._turns):
            return
        row = self._turns[index][1]
        start, end = 0, len(row["body"])
        selection = self.transcript.tag_ranges("sel")
        if selection:
            first, last = f"message_start_{index}", f"message_end_{index}"
            if self.transcript.compare(selection[0], "<", first) or self.transcript.compare(selection[1], ">", last):
                messagebox.showinfo("Remember again", "Select text inside the chosen message.", parent=self)
                return
            start = len(self.transcript.get(first, selection[0]))
            end = start + len(self.transcript.get(*selection))
        if not messagebox.askyesno(
            "Remember again",
            "Allow AI to use the chosen passage as new evidence? Archived copies stay excluded.",
            parent=self,
        ):
            return
        try:
            self.app.store.remember_span(row["id"], start, end)
        except ValueError as error:
            messagebox.showinfo("Remember again", str(error), parent=self)
            return
        self.app.privacy_changed()
        self.app.jobs.ask(row["id"])
        self._remember_state()

    def _click_source(self, event):
        tags = self.transcript.tag_names(f"@{event.x},{event.y}")
        for tag in tags:
            if tag.startswith("turn_"):
                self.turn_picker.current(int(tag.removeprefix("turn_")))
                self._remember_state()
                return self._open_source()
        return "break"

    def _open_source(self, _event=None):
        index = self.turn_picker.current()
        if 0 <= index < len(self._turns):
            row = self._turns[index][1]
            try:
                self.app.evidence(row["id"], row["body"])
            except ValueError:
                messagebox.showinfo("Conversations", "This source is no longer available.", parent=self)
                self.refresh()
        return "break"
