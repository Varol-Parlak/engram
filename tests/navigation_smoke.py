"""Verify every tab at minimum window size, keyboard routes and theme persistence."""
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk

from tests.desktop_smoke import launch


def run():
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        app = launch(folder)
        root = app.root
        try:
            root.geometry("990x690")
            root.deiconify()
            app.library.project("Synthetic project", "Small project for keyboard and theme testing.")
            app.refresh()
            root.update()
            assert len(app.book.tabs()) == 8
            for dark in (False, True):
                if dark:
                    app.mode.invoke()
                root.update()
                assert ttk.Style(root).theme_use() == ("engram-dark" if dark else "engram-light")
                for i in range(8):
                    root.focus_force()
                    root.update()
                    root.event_generate(f"<Control-Key-{i + 1}>")
                    root.update()
                    assert app.book.index("current") == i, (i, app.book.select())
                    assert not app.errors, app.errors
                assert app.status.actions.winfo_width() >= app.status.actions.winfo_reqwidth(), (
                    app.status.actions.winfo_width(), app.status.actions.winfo_reqwidth())
                assert app.book.identify(20, 10)
                assert any(app.book.index(f"@{x},10") == 7 for x in range(10, app.book.winfo_width(), 5)
                           if app.book.identify(x, 10))
            root.event_generate("<Control-k>")
            root.update()
            assert app.book.select() == str(app.ask)
            root.event_generate("<Control-l>")
            root.update()
            assert app.book.select() == str(app.find)
            app.shortcuts()
            root.update()
            popup, = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
            popup.destroy()
            assert not app.errors, app.errors
        finally:
            app.close()
        app = launch(folder)
        try:
            assert app.dark and ttk.Style(app.root).theme_use() == "engram-dark"
            assert app.book.select() == str(app.dashboard)
        finally:
            app.close()
    print("All eight tabs, shortcuts and saved light/dark preference passed at 990x690")


if __name__ == "__main__":
    run()
