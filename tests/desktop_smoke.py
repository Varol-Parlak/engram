"""Run manually with python -m tests.desktop_smoke on Windows with Tk."""
from concurrent.futures import Future
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import tkinter as tk
from tkinter import ttk
from unittest.mock import patch

from engram.app import App
from engram.jobs import Classification
from engram.library import Library
from engram.model_settings import Settings
from engram.store import Store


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


def check_foreign_restore(app, folder):
    snapshot = folder / "foreign.db"
    body = "A malachite sample preserves the foreign restore test evidence."
    with closing(Store(snapshot)) as store:
        library = Library(store)
        pid = library.project("Foreign test project")
        rid = store.capture("sample.md", body)
        library.manual("Foreign sample", "note", "mentioned", pid, revision_id=rid, quote=body)
    with patch("engram.status.filedialog.askopenfilename", return_value=str(snapshot)), \
            patch("engram.status.messagebox.askokcancel", return_value=True):
        app.status._restore()
        assert not app.store.ai_available()
        assert app.store.find("malachite")[0]["id"] == rid
        assert not app.store.ai_body(rid)
        assert app.store.get("privacy_pause") in app.status.ai_summary.cget("text")
        assert not list((app.home / "Views" / "Projects").glob("*.md"))
        assert app.jobs.queue.totals()["pending"] >= 1
        app.status._toggle_ai()
    assert app.store.ai_available() and app.store.ai_body(rid) == body
    assert any("Foreign sample" in p.read_text(encoding="utf-8")
               for p in (app.home / "Views" / "Projects").glob("*.md"))


def check_history_controls(app):
    revisions = [app.store.capture(f"old-series-{n}.md", f"Historical example number {n}.", written="2024-06-01")
                 for n in range(64)]
    with app.store.db:
        app.store.db.executemany("DELETE FROM ai_jobs WHERE revision_id=?", ((rid,) for rid in revisions))
    app.status.open_history()
    window = app.status.history_window
    body, = window.winfo_children()
    fields = [child for child in body.winfo_children() if isinstance(child, ttk.Entry)]
    fields[0].insert(0, "old-series-")
    controls, = (child for child in body.winfo_children() if isinstance(child, ttk.Frame))
    preview, start = controls.winfo_children()
    preview.invoke()
    deadline = monotonic() + 10
    while start.instate(["disabled"]):
        app.root.update()
        if monotonic() >= deadline:
            raise TimeoutError("Historical preview stalled")
        sleep(0.02)
    start.invoke()
    assert app.jobs.queue.rescan_status()[1]["pending"] == 64
    app.status.resume_history.invoke()
    assert app.jobs.queue.active_rescan()[1] == "paused"
    app.status.resume_history.invoke()
    assert app.jobs.queue.active_rescan()[1] == "active"
    with patch("engram.status.messagebox.askokcancel", return_value=True):
        app.status.cancel_history.invoke()
    assert not app.jobs.queue.active_rescan()
    assert app.jobs.queue.rescan_status()[1]["cancelled"] == 64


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
            assert app.jobs.queue.totals()["pending"] == 1
        finally:
            app.close()
        app = launch(folder)
        try:
            app.find.query.set("altyazi")
            app.find.refresh()
            assert app.find.selected()["offset"] == source.read_bytes().decode().index("Oyunlar")
            assert app.find.preview.tag_ranges("match")
            app.library.project("Nimbos", "A coding assistant")
            poll(app)
            assert app.jobs.queue.totals()["pending"] == 1
            assert not app.library.proposals
            row = app.find.selected()
            app.library.queue_local(row["id"], [
                dict(title="Voice commands", quote=text.splitlines()[0], kind="idea", state="suggested",
                     project_id=None),
                dict(title="Game subtitles", quote=text.splitlines()[1], kind="idea", state="suggested",
                     project_id=None),
            ])
            app.refresh()
            assert {p["title"] for p in app.library.proposals.values()} == {"Voice commands", "Game subtitles"}
            app.review.accept.invoke()
            app.root.update()
            assert len(app.library.items) == 1
            app.rebuild()
            assert list((app.home / "Views" / "Projects").glob("*.md"))
            snapshot = folder / "before-rename.db"
            app.store.backup(snapshot)
            pid = next(iter(app.library.projects))
            app.library.project("Renamed", project_id=pid)
            app.changed()
            settings = Settings.from_store(app.store)
            job = Classification(app.jobs.queue.claim(), {}, settings)
            old = Future()
            with patch("engram.status.filedialog.askopenfilename", return_value=str(snapshot)), \
                    patch("engram.status.messagebox.askokcancel", return_value=True):
                app.jobs.future = old
                app.jobs.work = "suggest", job, (app.jobs.epoch, app.store.ai_epoch(), settings)
                app.status._restore()
                assert app.library.projects[pid]["name"] == "Renamed"
                assert "Library busy" in app.footer.cget("text")
                old.set_result(None)
                app.status._restore()
                app.jobs._finish_future(old)
                app.jobs.future = None
            assert app.store.get("roots") == [] and app.store.get("paused")
            assert app.jobs.queue.totals()["pending"] == 1
            page, = (app.home / "Views" / "Projects").glob("*.md")
            assert page.read_text(encoding="utf-8").startswith("# Nimbos")
            assert len(app.library.proposals) == 1 and len(app.library.items) == 1
            assert source.read_text(encoding="utf-8") == text
            check_foreign_restore(app, folder)
            check_history_controls(app)
            assert not app.errors, app.errors
        finally:
            app.close()
    print("Desktop capture, restart, review, Markdown, restore and historical queue controls passed")


if __name__ == "__main__":
    run()
