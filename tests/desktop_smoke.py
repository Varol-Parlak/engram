"""Run manually with python -m tests.desktop_smoke on Windows with Tk."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import tkinter as tk
from unittest.mock import patch

from engram.app import App


def poll(app):
    deadline = monotonic() + 10
    app.scan_now()
    while app.busy:
        app.root.update()
        if monotonic() > deadline:
            raise TimeoutError("Scan stalled")
        sleep(0.02)
    app.root.update()


def launch(folder):
    root = tk.Tk()
    root.withdraw()
    app = App(root, folder / "app", shell=False)
    app.errors = []
    root.report_callback_exception = lambda *args: app.errors.append(args[1])
    return app


def run():
    with TemporaryDirectory() as tmp, patch("engram.windows.on_battery", return_value=False), \
            patch("engram.windows.heavy_load", return_value=False):
        folder = Path(tmp)
        inbox = folder / "inbox"
        inbox.mkdir()
        source = inbox / "note.md"
        text = "Nimbos’a sesli komut eklesem güzel olur.\nOyunlar için gerçek zamanlı altyazı."
        source.write_text(text, encoding="utf-8")
        app = launch(folder)
        try:
            assert app.store.get("roots", []) == []
            app.store.set("roots", [str(inbox)])
            poll(app)
            poll(app)
            assert not app.errors, app.errors
            assert len(app.store.revisions()) == 1
        finally:
            app.close()
        app = launch(folder)
        try:
            app.find.query.set("altyazi")
            app.find.refresh()
            assert app.find.selected()["offset"] == source.read_bytes().decode().index("Oyunlar")
            assert app.find.preview.tag_ranges("match")
            app.library.project("Nimbos", "A coding assistant")
            app.store.set("hints", True)
            poll(app)
            assert {p["title"] for p in app.library.proposals.values()} == {"Voice commands", "Game subtitles"}
            app.review.accept.invoke()
            app.root.update()
            assert len(app.library.items) == 1
            app.rebuild()
            assert list((app.home / "Views" / "Projects").glob("*.md"))
            assert source.read_text(encoding="utf-8") == text
            assert not app.errors, app.errors
        finally:
            app.close()
    print("Desktop capture, restart, passage preview, review and Markdown rebuild passed")


if __name__ == "__main__":
    run()
