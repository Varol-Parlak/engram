"""Review suggestions and organize the local library in Tk."""
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText



KINDS = ("idea", "task", "decision", "note")
STATES = ("suggested", "open", "decided", "done", "postponed", "mentioned")


def _selected(tree):
    return next(iter(tree.selection()), None)


def _select(tree, preferred):
    children = tree.get_children()
    target = preferred if preferred in children else next(iter(children), None)
    if target is not None:
        tree.selection_set(target)
        tree.focus(target)
        tree.see(target)


def _table(parent, columns, height=6):
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    tree = ttk.Treeview(frame, columns=[key for key, _, _ in columns], show="headings",
                        selectmode="browse", height=height)
    for key, heading, width in columns:
        tree.heading(key, text=heading, anchor="w")
        tree.column(key, width=width, minwidth=min(width, 70), stretch=key in {"title", "summary", "name"})
    scrollbar = ttk.Scrollbar(frame, command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)
    return tree


def _text(parent, height):
    return ScrolledText(parent, height=height, width=24, wrap="word", bg="white", fg="#192a40",
                        font=("Segoe UI", 10), relief="flat", padx=9, pady=7, state="disabled")


def _show(text, value):
    text.configure(state="normal")
    text.delete("1.0", "end")
    text.insert("1.0", value)
    text.configure(state="disabled")


def _buttons(parent):
    bar = ttk.Frame(parent)
    bar.pack(side="bottom", fill="x", pady=(8, 0))
    return bar


def _button(parent, label, command, *, primary=False, side="left"):
    button = ttk.Button(parent, text=label, command=command,
                        style="Accent.TButton" if primary else "TButton")
    button.pack(side=side, padx=(0, 5))
    return button


def _enable(button, enabled):
    button.state(["!disabled" if enabled else "disabled"])


def _dialog(parent, title):
    dialog = tk.Toplevel(parent)
    dialog.title(title)
    dialog.transient(parent.winfo_toplevel())
    dialog.bind("<Escape>", lambda event: dialog.destroy())
    dialog.grab_set()
    content = ttk.Frame(dialog, padding=16)
    content.pack(fill="both", expand=True)
    return dialog, content


def _field(parent, label, row, *, values=None):
    ttk.Label(parent, text=label).grid(row=row, column=0, sticky="nw", padx=(0, 8), pady=5)
    widget = (ttk.Entry(parent, width=24) if values is None else
              ttk.Combobox(parent, values=values, state="readonly", width=22))
    widget.grid(row=row, column=1, sticky="ew", pady=3)
    return widget


def _ordered(rows, key):
    return sorted(rows, key=lambda row: (row[key].casefold(), row["id"]))


class _ItemForm(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent)
        self.columnconfigure(1, weight=1)
        self.title = _field(self, "Title", 0)
        self.kind = _field(self, "Kind", 1, values=KINDS)
        self.state = _field(self, "State", 2, values=STATES)
        self.project = _field(self, "Project", 3, values=())
        self.project_ids = [None]

    def load(self, data, projects, *, enabled=True):
        ordered = _ordered(projects.values(), "name")
        self.project_ids = [None] + [project["id"] for project in ordered]
        names = ["Unfiled"] + [project["name"] for project in ordered]
        choices = [f"{name} ({index})" if names.count(name) > 1 else name
                   for index, name in enumerate(names)]
        self.project.configure(values=choices)
        for widget in (self.title, self.kind, self.state, self.project):
            widget.state(["!disabled"])
        self.title.delete(0, "end")
        self.title.insert(0, data.get("title", ""))
        self.kind.set(data.get("kind", "note") if enabled else "")
        self.state.set(data.get("state", "mentioned") if enabled else "")
        project_id = data.get("project_id")
        if enabled:
            self.project.current(self.project_ids.index(project_id) if project_id in self.project_ids else 0)
        else:
            self.project.set("")
            for widget in (self.title, self.kind, self.state, self.project):
                widget.state(["disabled"])

    def values(self):
        index = self.project.current()
        return {"title": self.title.get(), "kind": self.kind.get(), "state": self.state.get(),
                "project_id": self.project_ids[index] if index >= 0 else None}


class _Evidence(ttk.Frame):
    def __init__(self, parent, app, height=3):
        super().__init__(parent)
        self.app = app
        self.entries = []
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 4))
        self.open = _button(bar, "Open source", self._open, side="right")
        self.picker = ttk.Combobox(bar, width=16, state="readonly")
        self.picker.pack(side="left", fill="x", expand=True, padx=(0, 5))
        self.picker.bind("<<ComboboxSelected>>", lambda event: self._display())
        self.quote = _text(self, height)
        self.quote.pack(fill="both", expand=True)

    def load(self, entries, empty):
        self.entries = list(entries)
        self.empty = empty
        self.picker.configure(values=[f"Passage {index}" for index in range(1, len(self.entries) + 1)])
        if self.entries:
            self.picker.current(0)
        else:
            self.picker.set("No passage")
        _enable(self.picker, len(self.entries) > 1)
        self._display()

    def _entry(self):
        index = self.picker.current()
        return self.entries[index] if 0 <= index < len(self.entries) else None

    def _display(self):
        entry = self._entry()
        _show(self.quote, entry["quote"] if entry else self.empty)
        _enable(self.open, bool(entry))

    def _open(self):
        entry = self._entry()
        if entry:
            self.app.evidence(entry["revision_id"], entry["quote"])


class _LibraryView(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(5, 12))
        self.app = app

    @property
    def library(self):
        return self.app.library

    def change(self, operation, *, parent=None):
        try:
            operation()
        except ValueError as exc:
            messagebox.showerror("Engram", str(exc), parent=parent or self)
            return False
        self.app.changed()
        return True


class Review(_LibraryView):
    def __init__(self, parent, app):
        super().__init__(parent, app)
        header = ttk.Frame(self)
        header.pack(fill="x", pady=(0, 8))
        self.count = ttk.Label(header, style="Title.TLabel")
        self.count.pack(side="left")
        _button(header, "Activity", self.activity, side="right")

        queue = ttk.Frame(self)
        queue.pack(side="left", fill="both", padx=(0, 12))
        self.queue = _table(queue, (("title", "Suggestion", 210),))
        self.queue.bind("<<TreeviewSelect>>", lambda event: self._display())

        detail = ttk.Frame(self)
        detail.pack(side="left", fill="both", expand=True)
        detail.columnconfigure(0, weight=1, uniform="review")
        detail.columnconfigure(1, weight=1, uniform="review")
        detail.rowconfigure(0, weight=1)

        sources = ttk.Frame(detail)
        sources.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        ttk.Label(sources, text="Source passage").pack(anchor="w", pady=(0, 4))
        self.incoming = _Evidence(sources, app, height=4)
        self.incoming.pack(fill="both", expand=True)
        self.target_label = ttk.Label(sources, wraplength=300, style="Muted.TLabel")
        self.target_label.pack(anchor="w", pady=(8, 4))
        self.existing = _Evidence(sources, app, height=3)

        edit = ttk.Frame(detail)
        edit.grid(row=0, column=1, sticky="nsew")
        ttk.Label(edit, text="Proposed item").pack(anchor="w", pady=(0, 4))
        self.provenance = ttk.Label(edit, style="Muted.TLabel", wraplength=300)
        self.provenance.pack(anchor="w", pady=(0, 4))
        self.form = _ItemForm(edit)
        self.form.pack(fill="x")
        self.accept = _button(_buttons(edit), "Accept", self._accept, primary=True)
        self.unfiled = _button(self.accept.master, "Keep unfiled", lambda: self._accept(unfiled=True))
        self.dismiss = _button(self.accept.master, "Dismiss", self._dismiss)
        self.current = None
        self.project_choices = None
        self.target_evidence = None

    def refresh(self):
        selected = _selected(self.queue)
        self.queue.delete(*self.queue.get_children())
        proposals = list(self.library.proposals.values())
        for proposal in proposals:
            self.queue.insert("", "end", iid=proposal["id"], values=(proposal["title"],))
        count = len(proposals)
        self.count.configure(text=f"{count} {'suggestion' if count == 1 else 'suggestions'}")
        _select(self.queue, selected)
        self._display()

    def _proposal(self):
        return self.library.proposals.get(_selected(self.queue))

    def _display(self):
        proposal = self._proposal()
        project_choices = tuple((project["id"], project["name"]) for project in self.library.projects.values())
        target, defaults = self.library.review_defaults(proposal["id"]) if proposal else (None, {})
        if self.current != (proposal, defaults) or self.project_choices != project_choices:
            engine = proposal.get("engine", "rules-v1") if proposal else None
            self.provenance.configure(text=("Offline rules" if engine == "rules-v1" else f"Generated by {engine}")
                                      if engine else "")
            self.form.load(defaults, self.library.projects, enabled=bool(proposal))
            self.incoming.load([proposal] if proposal else [], "New suggestions appear here when available.")
            self.current, self.project_choices = (proposal, defaults), project_choices
        for button in (self.accept, self.unfiled, self.dismiss):
            _enable(button, bool(proposal))
        if target:
            self.target_label.configure(text=f"Existing item · {target['title']} ({target['state']})")
            evidence = sorted(target["evidence"], key=lambda proof: proof.get("written", ""), reverse=True)
            if evidence != self.target_evidence:
                self.existing.load(evidence, "This item has no source passages.")
                self.target_evidence = evidence
            if not self.existing.winfo_manager():
                self.existing.pack(fill="both", expand=True)
        else:
            self.target_label.configure(text="The original target is unavailable."
                                        if proposal and proposal.get("target_id") else "")
            self.existing.pack_forget()

    def _accept(self, *, unfiled=False):
        proposal = self._proposal()
        if proposal:
            edits = {key: value for key, value in self.form.values().items() if value != self.current[1][key]}
            if unfiled:
                edits["project_id"] = None
            self.change(lambda: self.library.accept(proposal["id"], **edits))

    def _dismiss(self):
        proposal = self._proposal()
        if proposal:
            self.change(lambda: self.library.dismiss(proposal["id"]))

    def activity(self):
        dialog, body = _dialog(self, "Activity")
        dialog.minsize(590, 270)
        bar = _buttons(body)
        undo = _button(bar, "Undo selected change", lambda: reverse(), primary=True)
        _button(bar, "Close", dialog.destroy, side="right")
        tree = _table(body, (("date", "Date", 140), ("action", "Action", 100), ("summary", "Details", 245),
                             ("status", "Status", 76)))

        def load():
            selected = _selected(tree)
            history = self.library.history()
            rows.clear()
            rows.update({str(entry["seq"]): entry for entry in history})
            tree.delete(*tree.get_children())
            for entry in sorted(history, key=lambda entry: entry["seq"], reverse=True):
                undo_event = entry["action"] == "Undo"
                status = "" if undo_event else ("Active" if entry["active"] else "Undone")
                tree.insert("", "end", iid=str(entry["seq"]), values=(entry["at"][:16].replace("T", " "),
                                                                    entry["action"], entry["summary"], status))
            _select(tree, selected)
            update_button()

        def update_button():
            entry = rows.get(_selected(tree))
            _enable(undo, bool(entry and entry["active"] and entry["action"] != "Undo"))

        def reverse():
            entry = rows.get(_selected(tree))
            if not entry or not entry["active"] or entry["action"] == "Undo":
                return
            seq = entry["seq"]
            try:
                dependencies = self.library.dependents(seq)
            except ValueError as exc:
                messagebox.showerror("Engram", str(exc), parent=dialog)
                return
            if dependencies:
                summaries = []
                for dep in dependencies:
                    later = rows.get(str(dep))
                    if later:
                        detail = f" · {later['summary']}" if later["summary"] else ""
                        summaries.append(f"{later['action']}{detail} (#{dep})")
                    else:
                        summaries.append(f"Generated suggestion update (#{dep})")
                if not messagebox.askyesno("Undo dependent changes",
                                           "Also undo these dependent changes?\n\n" + "\n".join(summaries),
                                           parent=dialog):
                    return
            if self.change(lambda: self.library.undo(seq, cascade=bool(dependencies)), parent=dialog):
                load()

        rows = {}
        tree.bind("<<TreeviewSelect>>", lambda event: update_button())
        load()
        tree.focus_set()


class Projects(_LibraryView):
    def __init__(self, parent, app):
        from .timeline_ui import show_timeline
        super().__init__(parent, app)
        directory = ttk.Frame(self)
        directory.pack(side="left", fill="both", padx=(0, 13))
        header = ttk.Frame(directory)
        header.pack(fill="x", pady=(0, 8))
        ttk.Label(header, text="Projects", style="Title.TLabel").pack(side="left")
        _button(header, "New project", lambda: self._project_form(), side="right")
        self.projects = _table(directory, (("name", "Name", 145), ("status", "Status", 76)))
        self.projects.bind("<<TreeviewSelect>>", lambda event: self._show_project())

        detail = ttk.Frame(self)
        detail.pack(side="left", fill="both", expand=True)
        header = ttk.Frame(detail)
        header.pack(fill="x")
        self.heading = ttk.Label(header, style="Title.TLabel", wraplength=450)
        self.heading.pack(side="left", fill="x", expand=True)
        self.edit_project = _button(header, "Edit project", lambda: self._project_form(self._project()), side="right")
        self.timeline = _button(header, "Timeline", lambda: show_timeline(app, self._project()["id"]), side="right")
        self.description = _text(detail, 2)
        self.description.pack(fill="x", pady=5)
        self.aliases = ttk.Label(detail, style="Muted.TLabel", wraplength=480)
        self.aliases.pack(fill="x", pady=(0, 5))
        actions = _buttons(detail)
        _button(actions, "Add item", self.manual, primary=True)
        self.edit_item = _button(actions, "Edit item", self._edit)
        self.merge_item = _button(actions, "Merge item", self._merge)
        _button(actions, "Track projects…", app.watch.manage, side="right")
        evidence = ttk.Frame(detail)
        evidence.pack(side="bottom", fill="x", pady=(6, 0))
        ttk.Label(evidence, text="Item evidence").pack(anchor="w", pady=(0, 3))
        self.evidence = _Evidence(evidence, app, height=2)
        self.evidence.pack(fill="x")
        self.items = _table(detail, (("title", "Item", 260), ("kind", "Kind", 78), ("state", "State", 100)),
                            height=4)
        self.items.bind("<<TreeviewSelect>>", lambda event: self._show_item())
        self.items.bind("<Double-1>", lambda event: self._edit() if self.items.identify_row(event.y) else None)
        self.items.bind("<Return>", lambda event: self._edit())

    def refresh(self):
        selected = _selected(self.projects)
        self.projects.delete(*self.projects.get_children())
        self.projects.insert("", "end", iid="unfiled:", values=("Unfiled", ""))
        for project in _ordered(self.library.projects.values(), "name"):
            self.projects.insert("", "end", iid=project["id"], values=(project["name"], project["status"]))
        _select(self.projects, selected)
        self._show_project()

    def _project(self):
        return self.library.projects.get(_selected(self.projects))

    def _item(self):
        return self.library.items.get(_selected(self.items))

    def _show_project(self):
        project = self._project()
        project_id = project["id"] if project else None
        self.heading.configure(text=project["name"] if project else "Unfiled")
        description = (project["description"] or "No description.") if project else "Items without a project appear here."
        _show(self.description, description)
        aliases = ", ".join(project["aliases"]) if project else ""
        self.aliases.configure(text=f"Aliases · {aliases}" if aliases else "")
        _enable(self.edit_project, bool(project))
        _enable(self.timeline, bool(project))
        selected = _selected(self.items)
        self.items.delete(*self.items.get_children())
        for item in _ordered(self.library.items.values(), "title"):
            if item["project_id"] == project_id:
                self.items.insert("", "end", iid=item["id"], values=(item["title"], item["kind"], item["state"]))
        _select(self.items, selected)
        self._show_item()

    def _show_item(self):
        item = self._item()
        self.evidence.load(item["evidence"] if item else [],
                           "This item has no source passages." if item else "Select an item to see its evidence.")
        _enable(self.edit_item, bool(item))
        _enable(self.merge_item, bool(item and len(self.library.items) > 1))

    def _project_form(self, project=None):
        dialog, body = _dialog(self, "Edit project" if project else "New project")
        data = project or {}
        body.columnconfigure(1, weight=1)
        name = _field(body, "Name", 0)
        name.insert(0, data.get("name", ""))
        ttk.Label(body, text="Description").grid(row=1, column=0, sticky="nw", padx=(0, 8), pady=5)
        description = ScrolledText(body, width=36, height=4, wrap="word", padx=6, pady=4)
        description.grid(row=1, column=1, sticky="ew", pady=3)
        description.insert("1.0", data.get("description", ""))
        aliases = _field(body, "Aliases (comma separated)", 2)
        aliases.insert(0, ", ".join(data.get("aliases", [])))
        status = _field(body, "Status", 3, values=("active", "paused", "archived"))
        status.set(data.get("status", "active"))
        actions = ttk.Frame(body)
        actions.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(8, 0))

        def save():
            saved = {}

            def write():
                saved["id"] = self.library.project(
                    name.get(), description.get("1.0", "end-1c"), aliases.get().split(","),
                    status.get(), project_id=data.get("id"))

            if self.change(write, parent=dialog):
                dialog.destroy()
                _select(self.projects, saved["id"])
                self._show_project()

        _button(actions, "Save project", save, primary=True)
        _button(actions, "Cancel", dialog.destroy)
        name.focus_set()

    def manual(self, row=None):
        self._item_form(row=row)

    def _edit(self):
        item = self._item()
        if item:
            self._item_form(item=item)

    def _item_form(self, *, item=None, row=None):
        dialog, body = _dialog(self, "Edit item" if item else "Add item")
        project = self._project()
        quote = (row.get("passage") or row.get("body")) if row else None
        title = " ".join(quote.split())[:120] if quote else ""
        form = _ItemForm(body)
        form.pack(fill="x")
        form.load(item or {"title": title, "project_id": project["id"] if project else None},
                  self.library.projects)
        tags_row = ttk.Frame(body)
        tags_row.pack(fill="x")
        tags_row.columnconfigure(1, weight=1)
        tags = _field(tags_row, "Tags (comma separated)", 0)
        tags.insert(0, ", ".join(item["tags"]) if item else "")
        if row:
            ttk.Label(body, text="Source passage").pack(anchor="w", pady=(8, 3))
            preview = _text(body, 4)
            preview.pack(fill="both", expand=True)
            _show(preview, quote)
        actions = _buttons(body)

        def save():
            values = form.values()
            saved = {}

            def write():
                saved["id"] = self.library.manual(**values, item_id=item["id"] if item else None,
                                                 revision_id=row["id"] if row else None, quote=quote,
                                                 tags=[tag.strip() for tag in tags.get().split(",") if tag.strip()])

            if self.change(write, parent=dialog):
                dialog.destroy()
                _select(self.projects, values["project_id"] or "unfiled:")
                self._show_project()
                _select(self.items, saved["id"])
                self._show_item()

        _button(actions, "Save item", save, primary=True)
        _button(actions, "Cancel", dialog.destroy)
        form.title.focus_set()
        form.title.selection_range(0, "end")

    def _merge(self):
        keep = self._item()
        if not keep:
            return
        dialog, body = _dialog(self, "Merge items")
        dialog.minsize(540, 255)
        ttk.Label(body, text=f"Keep “{keep['title']}” and merge evidence from the selected item.",
                  wraplength=520).pack(anchor="w", pady=(0, 7))
        actions = _buttons(body)
        merge = _button(actions, "Merge selected item", lambda: save(), primary=True)
        _button(actions, "Cancel", dialog.destroy)
        tree = _table(body, (("title", "Item to merge", 240), ("kind", "Kind", 75), ("project", "Project", 125)))

        def save():
            other = _selected(tree)
            if other and self.change(lambda: self.library.merge(keep["id"], other), parent=dialog):
                dialog.destroy()

        for item in _ordered(self.library.items.values(), "title"):
            if item["id"] != keep["id"]:
                project = self.library.projects.get(item["project_id"])
                tree.insert("", "end", iid=item["id"], values=(item["title"], item["kind"],
                                                               project["name"] if project else "Unfiled"))
        _select(tree, None)
        _enable(merge, bool(_selected(tree)))
        tree.bind("<<TreeviewSelect>>", lambda event: _enable(merge, bool(_selected(tree))))
        tree.focus_set()
