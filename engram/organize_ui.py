"""Review suggestions and organize the local library in Tk."""
import tkinter as tk
from time import monotonic
from tkinter import messagebox, ttk

from . import appearance
from .library import KINDS as ITEM_KINDS, STATES as ITEM_STATES
from .store import now

KINDS = tuple(sorted(ITEM_KINDS))
STATES = tuple(sorted(ITEM_STATES))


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
    return appearance.ScrollableText(parent, height=height, width=24, wrap="word",
                                     padx=12, pady=9, spacing2=2, spacing3=4, state="disabled")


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
    content = ttk.Frame(dialog, padding=20)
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
        self.forget = _button(bar, "Forget…", self._forget, side="right")
        self.picker = ttk.Combobox(bar, width=16, state="readonly")
        self.picker.pack(side="left", fill="x", expand=True, padx=(0, 5))
        self.picker.bind("<<ComboboxSelected>>", lambda event: self._display())
        self.quote = _text(self, height)
        self.quote.pack(fill="both", expand=True)

    def load(self, entries, empty):
        self.entries = list(entries)
        self.empty = empty
        self.picker.configure(values=[" · ".join(filter(None, (str(i), e.get("written", "")[:10],
                                                               e.get("speaker"), e.get("role"))))
                                      for i, e in enumerate(self.entries, 1)])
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
        _enable(self.forget, bool(entry))

    def _forget(self):
        entry = self._entry()
        if not entry:
            return
        quote = entry["quote"]
        offset = 0
        if self.quote.tag_ranges("sel"):
            offset = len(self.quote.get("1.0", "sel.first"))
            quote = self.quote.get("sel.first", "sel.last")
        if not quote.strip():
            return
        if not messagebox.askokcancel("Forget passage", "Remove dependent AI memories and block this text "
                "and copies from future AI use? The original remains in manual search. Older backups and "
                "exports can still contain it.\n\n" + quote[:400], parent=self):
            return
        try:
            rid = entry["revision_id"]
            source = self.app.store.db.execute("SELECT body FROM revisions WHERE id=?", (rid,)).fetchone()
            if not source or quote not in source[0]:
                raise ValueError("This passage has changed. Open its source again.")
            start = entry.get("start", source[0].find(entry["quote"])) + offset
            if start < 0 or source[0][start:start + len(quote)] != quote:
                raise ValueError("The evidence no longer matches this selection.")
            self.app.store.forget_span(rid, start, start + len(quote))
            self.app.privacy_changed()
        except ValueError as exc:
            messagebox.showerror("Forget passage", str(exc), parent=self)

    def _open(self):
        entry = self._entry()
        if entry:
            self.app.evidence(entry["revision_id"], entry["quote"])


class _LibraryView(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(0, 14, 0, 10))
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
        _button(header, "Local trial…", self._trial, side="right")
        self.started = None
        self.bind("<Map>", lambda _: self._start_timer())
        self.bind("<Unmap>", lambda _: setattr(self, "started", None))

        queue = ttk.Frame(self)
        queue.pack(side="left", fill="both", padx=(0, 12))
        self.queue = _table(queue, (("title", "Suggestion", 230),))
        self.queue.bind("<<TreeviewSelect>>", lambda event: self._display())

        detail = ttk.Frame(self)
        detail.pack(side="left", fill="both", expand=True)
        detail.columnconfigure(0, weight=1, uniform="review")
        detail.columnconfigure(1, weight=1, uniform="review")
        detail.rowconfigure(0, weight=1)

        sources = ttk.Frame(detail)
        sources.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        ttk.Label(sources, text="SOURCE PASSAGE", style="Section.TLabel").pack(anchor="w", pady=(0, 6))
        self.incoming = _Evidence(sources, app, height=4)
        self.incoming.pack(fill="both", expand=True)
        self.target_label = ttk.Label(sources, wraplength=300, style="Muted.TLabel")
        self.target_label.pack(anchor="w", pady=(10, 4))
        self.existing = _Evidence(sources, app, height=3)

        edit = ttk.Frame(detail)
        edit.grid(row=0, column=1, sticky="nsew")
        ttk.Label(edit, text="PROPOSED ITEM", style="Section.TLabel").pack(anchor="w", pady=(0, 6))
        self.provenance = ttk.Label(edit, style="Muted.TLabel", wraplength=300)
        self.provenance.pack(anchor="w", pady=(0, 4))
        self.form = _ItemForm(edit)
        self.form.pack(fill="x")
        self.resolve = ttk.Button(edit, text="Choose target or action…", command=self._resolve)
        self.resolve.pack(anchor="w", pady=(6, 0))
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

    def _trial(self):
        store = self.app.store
        if store.get("trial_started"):
            from .trial import summarize
            dialog, body = _dialog(self, "Local seven-day trial")
            result = summarize(store)
            exposure, review = result["exposure"], result["review"]
            delay = result["queue"]["capture_to_classification_seconds"]
            audit = result["skipped_audit"]
            report = [f"{result['since'][:10]}  –  {result['until'][:10]}",
                      "Seven days observed" if result["seven_days_observed"] else "Trial in progress",
                      "", f"{exposure['captures']} captures · {exposure['sources']} sources",
                      f"{exposure['classified_inputs']} of {exposure['eligible_inputs']} eligible inputs analyzed",
                      f"Median capture to analysis time · {delay['median'] if delay['count'] else '—'} s",
                      "", f"{review['proposals_queued']} proposals · {review['accepted']} accepted",
                      f"{review['accepted_with_edits']} edited · {review['rejected']} dismissed",
                      f"{review['changes_undone']} changes undone",
                      f"Median review time · {review['seconds']['median'] or '—'} s",
                      "", f"{audit['eligible_completed_without_proposals']} eligible inputs produced no suggestions"]
            if audit["revision_ids"]:
                ttk.Label(body, text="Inspect a sample of skipped inputs").pack(anchor="w")
                picker = ttk.Combobox(body, values=audit["revision_ids"], state="readonly")
                picker.current(0)
                picker.pack(fill="x")

                def inspect():
                    rid = picker.get()
                    if segments := store.ai_segments(rid):
                        self.app.evidence(rid, segments[0][1])

                _button(_buttons(body), "Open sampled source", inspect)
            output = _text(body, 18)
            output.configure(width=62)
            output.pack(fill="both", expand=True)
            _show(output, "\n".join(report))
            _button(_buttons(body), "Close", dialog.destroy)
        elif messagebox.askokcancel("Start a local seven-day trial?",
                "Track time spent reviewing suggestions for seven days. Only dates and elapsed "
                "seconds are saved in this library. No data leaves the computer. "
                "Return here for review counts and a sample of skipped records.", parent=self):
            store.set("trial_started", now())
            self._start_timer()

    def _start_timer(self):
        self.started = monotonic() if self.winfo_ismapped() and self._proposal() else None

    def _review_change(self, operation, *, parent=None):
        from datetime import datetime, timedelta
        store = self.app.store
        start = self.started
        if not self.change(operation, parent=parent):
            return False
        if start is not None and (trial := store.get("trial_started")):
            stamp = now()
            if datetime.fromisoformat(stamp) < datetime.fromisoformat(trial) + timedelta(days=7):
                samples = store.get("trial_review_seconds", [])
                store.set("trial_review_seconds", [*samples[-499:], [stamp, round(monotonic()-start, 3)]])
        return True

    def _display(self):
        proposal = self._proposal()
        project_choices = tuple((project["id"], project["name"]) for project in self.library.projects.values())
        target, defaults = self.library.review_defaults(proposal["id"]) if proposal else (None, {})
        if self.current != (proposal, defaults) or self.project_choices != project_choices:
            engine = proposal.get("engine", "rules-v1") if proposal else None
            details = []
            if proposal:
                details = [proposal.get("action", "create").capitalize(), engine, proposal.get("strength"),
                           proposal.get("assessment"), proposal.get("uncertainty"), proposal.get("reason")]
                for relation in proposal.get("relations", []):
                    other = self.library.items.get(relation["target_id"], {})
                    details.append(f"{relation['type']} → {other.get('title', 'unavailable')}")
            self.provenance.configure(text=" · ".join(str(v).replace("_", " ") for v in details if v))
            self.form.load(defaults, self.library.projects, enabled=bool(proposal))
            self.incoming.load((proposal.get("evidence") or [proposal]) if proposal else [],
                               "New suggestions appear here when available.")
            self.current, self.project_choices = (proposal, defaults), project_choices
            self._start_timer()
        for button in (self.accept, self.unfiled, self.dismiss, self.resolve):
            _enable(button, bool(proposal))
        if proposal and proposal.get("action") == "review":
            _enable(self.accept, False)
            _enable(self.unfiled, False)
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
            self._review_change(lambda: self.library.accept(proposal["id"], **edits))

    def _resolve(self):
        proposal = self._proposal()
        if not proposal:
            return
        dialog, body = _dialog(self, "Review change")
        ttk.Label(body, text=proposal["title"], wraplength=520, style="Title.TLabel").pack(anchor="w")
        ttk.Label(body, text="Select an existing item to update or attach evidence. "
                  "Create separately leaves existing items unchanged.", wraplength=520).pack(anchor="w", pady=6)
        actions = _buttons(body)
        tree = _table(body, (("title", "Existing item", 215), ("project", "Project", 120),
                             ("state", "Current state", 105), ("date", "Evidence", 100)))
        for item in _ordered(self.library.items.values(), "title"):
            project = self.library.projects.get(item["project_id"], {}).get("name", "Unfiled")
            stamp = max((e["written"] for e in item["evidence"]), default="")
            tree.insert("", "end", iid=item["id"], values=(item["title"], project, item["state"], stamp[:10]))
        if proposal.get("target_id") in self.library.items:
            _select(tree, proposal["target_id"])

        def apply(operation):
            target = None if operation == "create" else _selected(tree)
            if not target and operation != "create":
                messagebox.showinfo("Choose an item", "Select the item to change.", parent=dialog)
                return
            edits = {} if operation == "attach" else {
                k: v for k, v in self.form.values().items() if v != self.current[1][k]}
            if self._review_change(lambda: self.library.accept(proposal["id"], operation=operation,
                                                        target_id=target, **edits), parent=dialog):
                dialog.destroy()

        for action, label in (("update", "Update selected"), ("attach", "Attach evidence"), ("create", "Create separately")):
            _button(actions, label, lambda op=action: apply(op))
        _button(actions, "Cancel", dialog.destroy, side="right")

    def _dismiss(self):
        proposal = self._proposal()
        if proposal:
            self._review_change(lambda: self.library.dismiss(proposal["id"]))

    def activity(self):
        dialog, body = _dialog(self, "Activity")
        dialog.minsize(590, 270)
        bar = _buttons(body)
        undo = _button(bar, "Undo selected change", lambda: reverse(), primary=True)
        _button(bar, "Close", dialog.destroy, side="right")
        tree = _table(body, (("date", "Date", 140), ("action", "Action", 100), ("summary", "Details", 245),
                             ("status", "Status", 76)))
        details = _text(body, 5)
        details.pack(fill="x", pady=6)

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
            lines = []
            if entry:
                lines.append(f"{entry['actor'].capitalize()} · {entry['summary']}")
                for field, value in entry.get("changes", {}).items():
                    old = entry.get("previous", {}).get(field, "—")
                    lines.append(f"{field.replace('_', ' ').capitalize()} · {old} → {value}")
                for proof in entry.get("evidence", []):
                    if self.app.store.ai_text(proof["quote"]):
                        lines.append(f"{proof.get('written', '')} · {proof.get('role', 'source')} · {proof['quote']}")
            _show(details, "\n".join(lines))

        def reverse():
            entry = rows.get(_selected(tree))
            if not entry or not entry["active"] or entry["action"] == "Undo":
                return
            seq = entry["seq"]
            try:
                dependencies = self.library.undo_preview(seq)["dependent"]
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
                if entry["actor"] == "automation":
                    messagebox.showinfo("Review later changes", "Review these dependent changes first.\n\n"
                                        + "\n".join(summaries), parent=dialog)
                    return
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
        self.forget_item = _button(actions, "Forget…", self._forget_item)
        self.links = _button(actions, "Links…", self._links)
        _button(actions, "Track projects…", app.watch.manage, side="right")
        evidence = ttk.Frame(detail)
        evidence.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Label(evidence, text="ITEM EVIDENCE", style="Section.TLabel").pack(anchor="w", pady=(0, 4))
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
        retired = {link["target_id"] for link in self.library.relationships.values()
                   if link["type"] == "supersedes" and self.library.safe_relation(link)}
        for item in _ordered(self.library.items.values(), "title"):
            if item["project_id"] == project_id:
                state = "Likely complete" if item.get("assessment") == "likely_complete" else item["state"]
                if item["id"] in retired:
                    state = "superseded"
                elif item["kind"] == "task" and self.library.task_review(item["id"]):
                    state += " · Review links"
                self.items.insert("", "end", iid=item["id"], values=(item["title"], item["kind"], state))
        _select(self.items, selected)
        self._show_item()

    def _show_item(self):
        item = self._item()
        if item and item["kind"] == "task" and self.library.task_review(item["id"]):
            self.links.configure(text="Review links…")
        else:
            self.links.configure(text="Links…")
        self.evidence.load(item["evidence"] if item else [],
                           "This item has no source passages." if item else "Select an item to see its evidence.")
        _enable(self.edit_item, bool(item))
        _enable(self.merge_item, bool(item and len(self.library.items) > 1))
        _enable(self.forget_item, bool(item and item["evidence"]))
        _enable(self.links, bool(item))

    def _links(self):
        item = self._item()
        if not item:
            return
        dialog, body = _dialog(self, "Linked memories")
        ttk.Label(body, text=item["title"], style="Title.TLabel", wraplength=510).pack(anchor="w", pady=6)
        actions = _buttons(body)
        tree = _table(body, (("from", "From", 175), ("relation", "Relationship", 125),
                             ("title", "To", 175)))
        evidence = _text(body, 4)
        evidence.pack(fill="x", pady=6)
        links = {}
        for link, other in self.library.neighbors(item["id"]):
            links[link["id"]] = link
            source = self.library.items[link["source_id"]]
            target = self.library.items[link["target_id"]]
            tree.insert("", "end", iid=link["id"], values=(source["title"], link["type"], target["title"]))

        def display(*_):
            link = links.get(_selected(tree))
            _enable(reject, bool(link))
            _show(evidence, "\n".join(e["quote"] for e in link["evidence"]) if link else "No links.")

        def remove():
            ident = _selected(tree)
            if ident and self.change(lambda: self.library.unlink(ident), parent=dialog):
                dialog.destroy()

        reject = _button(actions, "Reject link", remove)
        _button(actions, "Add link…", lambda: self._add_link(dialog, item))
        _button(actions, "Close", dialog.destroy, side="right")
        tree.bind("<<TreeviewSelect>>", display)
        _select(tree, None)
        display()

    def _add_link(self, parent, item):
        dialog, body = _dialog(parent, "Add link")
        ttk.Label(body, text=item["title"], wraplength=490).pack(anchor="w")
        relation = ttk.Combobox(body, state="readonly", values=("implements", "addresses", "blocks",
                                                                "adopts", "settles"))
        relation.current(0)
        relation.pack(anchor="w", pady=7)
        actions = _buttons(body)
        tree = _table(body, (("title", "Related memory", 245), ("kind", "Kind", 90), ("project", "Project", 145)))
        for other in _ordered(self.library.items.values(), "title"):
            if other["id"] == item["id"] or not self.library.safe_item(other):
                continue
            name = self.library.projects.get(other["project_id"], {}).get("name", "Unfiled")
            tree.insert("", "end", iid=other["id"], values=(other["title"], other["kind"], name))

        def create():
            target = _selected(tree)
            if not target:
                messagebox.showinfo("Add link", "Select the related memory.", parent=dialog)
                return
            proof = item["evidence"] + self.library.items[target]["evidence"]
            if self.change(lambda: self.library.link(item["id"], target, relation.get(),
                                                      project_id=item["project_id"], evidence=proof),
                           parent=dialog):
                parent.destroy()

        _button(actions, "Save link", create, primary=True)
        _button(actions, "Cancel", dialog.destroy, side="right")

    def _forget_item(self):
        item = self._item()
        if not item or not messagebox.askokcancel("Forget memory", "Forget this memory and exclude all its "
                "supporting passages from AI? To exclude only one, use Forget beside that passage. "
                "Originals remain searchable. Backups and exports may retain this information.\n\n"
                + item["title"], parent=self):
            return
        try:
            self.library.forget(item_id=item["id"])
            self.app.privacy_changed()
        except ValueError as exc:
            messagebox.showerror("Forget memory", str(exc), parent=self)

    def _project_form(self, project=None):
        dialog, body = _dialog(self, "Edit project" if project else "New project")
        data = project or {}
        body.columnconfigure(1, weight=1)
        name = _field(body, "Name", 0)
        name.insert(0, data.get("name", ""))
        ttk.Label(body, text="Description").grid(row=1, column=0, sticky="nw", padx=(0, 8), pady=5)
        description = appearance.ScrollableText(body, width=36, height=4, wrap="word", padx=10, pady=8)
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
