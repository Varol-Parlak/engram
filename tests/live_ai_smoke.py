"""Optional live Ollama test. Only invented data enters the temporary profile."""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from tkinter import Tk
from unittest.mock import patch

from engram.app import App
from engram.threads import get_thread


def wait(app, done, timeout=170):
    start = monotonic()
    while not done():
        if monotonic() - start > timeout:
            raise TimeoutError(app.ai_status.cget("text"))
        app.root.update()
        if app.errors:
            raise app.errors[0]
        sleep(.035)


def run():
    with TemporaryDirectory() as work, patch("engram.windows.on_battery", return_value=False), \
            patch("engram.windows.heavy_load", return_value=False):
        home = Path(work)
        export = home / "conversations.json"
        note = "Cedar için karanlık mod eklesek güzel olur."
        export.write_text(json.dumps([{"id": "sample", "title": "Interface", "mapping": {
            "one": {"message": {"id": "one", "author": {"role": "user"},
                                "content": {"content_type": "text", "parts": [note]}}},
            "two": {"parent": "one", "message": {"id": "two", "author": {"role": "assistant"},
                      "content": {"content_type": "text", "parts": ["A night theme would help."]}}}
        }}]), encoding="utf-8")
        root = Tk()
        root.withdraw()
        app = App(root, home / "data", shell=False, local_ai=True)
        app.errors = []
        root.report_callback_exception = lambda *args: app.errors.append(args[1])
        try:
            app.library.project("Cedar")
            app.changed()
            with patch("engram.app.filedialog.askopenfilename", return_value=str(export)), \
                    patch("engram.app.messagebox.showinfo"), patch("engram.app.messagebox.showwarning"):
                app.import_button.invoke()
                wait(app, lambda: not app.importing)
            assert len(app.store.revisions()) == 2
            wait(app, lambda: "3/3 passages indexed" in app.ai_status.cget("text"))
            db = sqlite3.connect(app.home / "vectors.sqlite3")
            try:
                assert db.execute("SELECT COUNT(*) FROM chunks WHERE length(vector)=3072").fetchone()[0] == 3
            finally:
                db.close()
            app.find.query.set("karanlık")
            wait(app, lambda: "vectors" in app.find.summary.cget("text"))
            selected = app.find.selected()
            assert selected["body"] == note
            assert len(get_thread(app.store, selected["id"])) == 2
            app.ask_button.invoke()
            wait(app, lambda: app.jobs.queue.totals()["pending"] == 0 and not app.jobs.future)
            assert not app.library.items
            assert all(p["quote"] in (note if p["speaker"] == "user" else "A night theme would help.")
                       for p in app.library.proposals.values())
            assert app.library.proposals or app.jobs.queue.failures(), "Expected classification or visible failure"
            print("Imported 2 ChatGPT messages, indexed 3 vectors, matched Turkish text, loaded both turns.")
            print("Local model proposals awaiting review:", len(app.library.proposals))
        finally:
            app.close()


if __name__ == "__main__":
    run()
