"""Periodic project discovery with cancellation and bounded UI work per tick."""
from pathlib import Path
import sqlite3
from threading import Event
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import monitor, windows
from .store import now


class ProjectWatch:
    def __init__(self, app):
        self.app = app
        self.running = False
        self.due = 0
        self.problems = []
        self.stop = Event()
        self.status = tk.StringVar(app.root, "")

    def reset(self):
        self.stop.set()
        self.due = 0
        self.problems = []
        self.status.set("")

    def start(self, manual=False):
        app = self.app
        parent = app.store.get("project_root", "")
        if not parent or self.running or app.importing or app.store.get("paused", False):
            return
        if not manual and (monotonic() < self.due or windows.on_battery() or windows.heavy_load()):
            return
        self.running = True
        self.stop = Event()
        self.status.set("Looking for project changes…")
        future = app.pool.submit(monitor.discover, parent, app.store.get("exclusions", []), self.stop)
        self.poll(future)

    def poll(self, future, updates=None):
        app = self.app
        if not future.done():
            app.root.after(100, self.poll, future)
            return
        if self.stop.is_set():
            self.running = False
            if updates is not None:
                # Earlier batches have already committed. Publish them even when
                # the user stops tracking or changes the approved parent.
                self.publish(future.result())
            return
        try:
            scan = future.result()
            if updates is None:
                updates = monitor.apply_updates(app.library, scan)
            deadline = monotonic() + 0.012
            for _ in updates:
                if monotonic() >= deadline:
                    self.status.set(f"Saving projects…  ·  {scan.commits} new commits")
                    app.root.after(10, self.poll, future, updates)
                    return
            self.problems = scan.problems
            self.status.set(f"{scan.created} new projects  ·  {scan.documents} READMEs  ·  "
                            f"{scan.commits} commits  ·  {len(scan.problems)} issues")
            app.store.set("project_check", now())
            self.publish(scan)
        except (OSError, ValueError, sqlite3.Error):
            self.problems = ["Project check interrupted. Check your folder and retry."]
            self.status.set(self.problems[0])
            app.jobs.invalidate()
            app.refresh()
        self.running = False
        self.due = monotonic() + 300
        app.status.refresh()

    def publish(self, scan):
        if scan.commits or scan.documents or scan.changed_heads:
            self.app.library.rebuild()
        if scan.created or scan.commits or scan.documents or scan.changed_heads:
            self.app.changed()

    def manage(self):
        app = self.app
        window = tk.Toplevel(app.root)
        window.title("Project folders")
        window.transient(app.root)
        window.bind("<Escape>", lambda _: window.destroy())
        frame = ttk.Frame(window, padding=22)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Project tracking", style="Title.TLabel").pack(anchor="w")
        ttk.Label(frame, text="Watch one parent folder. Every five minutes Engram checks each direct "
                  "subfolder for a README and up to 100 recent local Git commit dates and subjects. "
                  "No source code or remote fetches. Status exclusions and Pause capture apply. "
                  "Stopping keeps previous snapshots.", wraplength=500, justify="left",
                  style="Muted.TLabel").pack(anchor="w", pady=(8, 12))
        parent = app.store.get("project_root", "")
        ttk.Label(frame, text=parent or "Tracking is off",
                  style="Mono.TLabel" if parent else "Muted.TLabel", wraplength=500).pack(anchor="w")
        ttk.Label(frame, textvariable=self.status, style="Muted.TLabel").pack(anchor="w", pady=(6, 14))
        actions = ttk.Frame(frame)
        actions.pack(fill="x")

        def change(path):
            self.reset()
            app.store.set("project_root", path)
            app.store.set("project_check", "")
            app.status.refresh()
            window.destroy()
            if path:
                self.start(manual=True)

        def choose():
            path = filedialog.askdirectory(parent=window, title="Choose the parent of your projects", mustexist=True)
            if path:
                try:
                    path = monitor.validate(Path(path), app.home, app.store.get("roots", []))
                except (OSError, RuntimeError, ValueError) as exc:
                    messagebox.showerror("Project folder unavailable", str(exc), parent=window)
                    return
                if messagebox.askokcancel("Track projects", f"Start watching this folder?\n\n{path}", parent=window):
                    change(path)

        ttk.Button(actions, text="Choose folder…", style="Accent.TButton", command=choose).pack(side="left")
        if parent:
            ttk.Button(actions, text="Stop tracking", command=lambda: change("")).pack(side="left", padx=8)
            ttk.Button(actions, text="Check now", command=lambda: self.start(manual=True),
                       state="disabled" if app.store.get("paused", False) else "normal").pack(side="right")
