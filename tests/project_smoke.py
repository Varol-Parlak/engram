"""Test project monitoring and the timeline dialog using a synthetic project."""
from pathlib import Path
from concurrent.futures import Future
from tempfile import TemporaryDirectory
from unittest.mock import patch
import tkinter as tk

from tests.desktop_smoke import launch
from tests.live_ai_smoke import wait
from engram import monitor


def run():
    with TemporaryDirectory() as tmp, patch("engram.windows.on_battery", return_value=False), \
            patch("engram.windows.heavy_load", return_value=False):
        root = Path(tmp)
        folder = root / "work" / "Test"
        folder.mkdir(parents=True)
        (folder / "README.md").write_text("A description of a new project.")
        app = launch(root)
        try:
            app.store.set("project_root", str(folder.parent))
            app.store.set("paused", True)
            app.watch.start(manual=True)
            assert not app.watch.running
            app.store.set("paused", False)
            app.watch.start()
            wait(app, lambda: not app.watch.running)
            pid, = app.library.projects
            assert len(app.store.revisions()) == 1
            app.open_project(pid)
            app.projects.timeline.invoke()
            app.root.update()
            dialog, = [w for w in app.root.winfo_children() if isinstance(w, tk.Toplevel)]
            dialog.destroy()
            (folder.parent / "Another").mkdir()
            app.watch.start(manual=True)
            app.watch.reset()
            wait(app, lambda: not app.watch.running)
            assert len(app.library.projects) == 1
            app.watch.start()
            wait(app, lambda: not app.watch.running)
            assert len(app.library.projects) == 2
            (folder.parent / "Third").mkdir()
            scan = monitor.discover(str(folder.parent), [])
            updates = monitor.apply_updates(app.library, scan)
            while not scan.created:
                next(updates)
            future = Future()
            future.set_result(scan)
            app.jobs.dirty = False
            app.watch.reset()
            app.watch.poll(future, updates)
            assert app.jobs.dirty and len(app.dashboard.projects.get_children()) == 3
            assert not app.errors, app.errors
        finally:
            app.close()
    print("Project tracking, pause, timeline and new folder detection passed")


if __name__ == "__main__":
    run()
