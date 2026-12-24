"""Run with python -m tests.dashboard_smoke on a desktop with Tk."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import tkinter as tk
from tkinter import ttk

from engram.appearance import apply
from engram.dashboard import Dashboard
from engram.library import Library
from engram.store import Store
from engram.timeline import overview


def run():
    with TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "dashboard.sqlite")
        root = tk.Tk()
        try:
            errors = []
            root.report_callback_exception = lambda _, value, __: errors.append(value)
            root.geometry("940x510")
            apply(root, dark=False)
            app = SimpleNamespace(root=root, library=Library(store), open_project=Mock(),
                                  watch=SimpleNamespace(manage=Mock()))
            book = ttk.Notebook(root)
            book.pack(fill="both", expand=True)
            dashboard = Dashboard(book, app)
            book.add(dashboard, text="Dashboard")
            dashboard.refresh()
            dashboard.focus_default()
            root.update()
            assert dashboard.project_status.cget("text") == "No active projects."
            assert dashboard.open_project.instate(["disabled"])
            dashboard.manage.invoke()
            app.watch.manage.assert_called_once_with()

            with patch("engram.library.now", return_value="2025-01-01T08:00:00Z"):
                demo = app.library.project("Demo", "Build the next report. " * 15)
                other = app.library.project("Other", "password=hidden-description")
                archived = app.library.project("Archive", status="archived")
                task = app.library.manual("Send the sample report", "task", "open", demo)
                app.library.manual("token=hidden-title", "idea", "postponed", demo)
                app.library.manual("Finished", "task", "done", demo)
                app.library.manual("Excluded", "task", "open", archived)
            store.capture(f"git://{demo}/1234567", "1234567 Add a report example",
                          written="2025-02-02T08:00:00Z", speaker="reference", root=f"project:{demo}")
            store.capture(f"git://{other}/7654321", "7654321 secret=hidden-ref",
                          written="2025-03-02T08:00:00Z", speaker="reference", root=f"project:{other}")

            with patch("engram.dashboard.timeline.overview", wraps=overview) as selected_overview:
                dashboard.refresh()
                root.update()
                selected_overview.assert_called_once_with(app.library, demo)
                assert dashboard.projects.get_children() == (demo, other)
                # The credential-bearing idea stays in manual records only.
                assert dashboard.projects.item(demo, "values") == ("Demo", "1", "2025-02-02")
                assert [label.cget("text") for label in dashboard.metrics] == ["2", "1", "0"]
                assert any(i["title"] == "token=hidden-title" for i in app.library.items.values())
                assert dashboard.stale.get_children() == (task,)
                assert dashboard.open_timeline.winfo_rooty() + dashboard.open_timeline.winfo_height() <= (
                    root.winfo_rooty() + root.winfo_height())

                dashboard.stale.selection_set(task)
                dashboard.stale.focus_force()
                root.update()
                dashboard.stale.event_generate("<Return>")
                dashboard.open_project.invoke()
                with patch("engram.dashboard.timeline_ui.show_timeline") as show:
                    dashboard.open_timeline.invoke()
                    show.assert_called_once_with(app, demo)
                assert [call.args for call in app.open_project.call_args_list] == [(demo, task), (demo,)]

                dashboard.projects.selection_set(other)
                root.update()
                assert not dashboard.stale.get_children()
                assert "hidden" not in dashboard.summary.cget("text")
                dashboard.refresh()
                root.update()
                assert dashboard.projects.selection() == (other,)
                assert [call.args[1] for call in selected_overview.call_args_list] == [demo, other, other]
                style = ttk.Style(root)
                surface = style.lookup("Card.TFrame", "background")
                apply(root, dark=True)
                root.update()
                assert style.lookup("Card.TFrame", "background") != surface
                assert not errors, errors
        finally:
            root.destroy()
            store.close()
    print("Dashboard empty state, activity, metrics, privacy, navigation and selection passed")


if __name__ == "__main__":
    run()
