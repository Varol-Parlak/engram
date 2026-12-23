"""Ask a question, follow a source and clear the transient conversation on Windows."""
import argparse
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from unittest.mock import patch

from engram.app import App
from tests.live_ai_smoke import wait


def run(live=False):
    text = "We decided to use a copper roof for the Cedar greenhouse."
    claim = dict(text="The Cedar greenhouse will have a copper roof.", quote="a copper roof", source=1)
    with TemporaryDirectory() as work, patch("engram.windows.on_battery", return_value=True), (
        nullcontext() if live else patch("engram.questions.answer_model.answer", return_value=[claim])
    ):
        root = tk.Tk()
        root.withdraw()
        app = App(root, Path(work), shell=False, local_ai=True)
        app.errors = []
        root.report_callback_exception = lambda *args: app.errors.append(args[1])
        try:
            app.store.capture("idea.md", text)
            app.show_ask()
            app.ask.query.set("Which roof material was chosen for the Cedar greenhouse?")
            app.ask.send.invoke()
            wait(app, lambda: app.ask.pending is None)
            assert app.ask.history, app.ask.status.get()
            assert "copper" in app.ask.history[-1][1].lower()
            app.ask.open_source.invoke()
            root.update()
            popup, = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
            assert popup.title() == "Stored evidence"
            popup.destroy()
            app.ask.clear()
            assert not app.ask.history and not app.ask.passages
            assert not app.errors, app.errors
        finally:
            app.close()
    print("Question, cited answer, source navigation and clearing passed", "(live)" if live else "(mocked)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    run(parser.parse_args().live)
