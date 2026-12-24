"""Run with python -m tests.ai_desktop_smoke on Windows with Tk."""

from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import tkinter as tk
from unittest.mock import patch

from engram import local_model, model_settings
from engram.app import App
from engram.store import Store


PROMPT = "Maybe add a command palette to Cedar."
REPLY = "A keyboard shortcut could open it."
QUERY = "navigation aid"
TITLE = "command palette"
SETTINGS = model_settings.Settings(model="qwen3:8b", num_ctx=4096, num_batch=64, temperature=0.25, think=True)


def write_export(path):
    export = [{"uuid": "smoke-thread", "name": "Cedar planning", "chat_messages": [
        {"uuid": "prompt", "sender": "human", "text": PROMPT,
         "created_at": "2025-01-02T10:00:00Z"},
        {"uuid": "reply", "sender": "assistant", "text": REPLY,
         "created_at": "2025-01-02T10:01:00Z"},
    ]}]
    path.write_text(json.dumps(export), encoding="utf-8")


def embed(texts, *, query=False):
    if query:
        return [[1.0, 0.0] if text == QUERY else [0.0, 1.0] for text in texts]
    return [[1.0, 0.0] if PROMPT in text else [0.0, 1.0] for text in texts]


def wait_for(app, condition, description):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        app.root.update()
        if condition():
            return
        sleep(0.02)
    raise TimeoutError(f"Timed out waiting for {description}: {app.status.ai_summary.cget('text')}. "
                       f"Failures: {[row['reason'] for row in app.jobs.queue.failures()]}")


def check_transcript(app):
    app.thread_button.invoke()
    window, = (child for child in app.root.winfo_children() if isinstance(child, tk.Toplevel))
    assert window.title() == "Conversation"
    panel, = window.winfo_children()
    transcript, = (child for widget in panel.winfo_children()
                   for child in widget.winfo_children() if isinstance(child, tk.Text))
    content = transcript.get("1.0", "end-1c")
    assert content.index(PROMPT) < content.index(REPLY)
    assert str(transcript.cget("state")) == "disabled"
    assert PROMPT in transcript.get("selected.first", "selected.last")
    window.destroy()


def check_model_settings(app):
    assert not app.store.get("background_ai_paused", False)
    app.model_controls.open()
    dialog = app.model_controls.dialog
    wait_for(app, lambda: SETTINGS.model in dialog.chooser.cget("values"), "installed model list")
    assert dialog.model.get() == model_settings.DEFAULT.model
    dialog.model.set(SETTINGS.model)
    dialog.chooser.event_generate("<<ComboboxSelected>>")
    wait_for(app, lambda: "100% GPU" in dialog.placement.get() and SETTINGS.model in dialog.placement.get(),
             "selected model placement")
    dialog.num_ctx.set("invalid")
    dialog.save()
    assert dialog.winfo_exists() and dialog.error.get()
    assert model_settings.Settings.from_store(app.store) == model_settings.DEFAULT
    dialog.num_ctx.set(2047)
    dialog.save()
    assert "2,048" in dialog.error.get()
    dialog.num_ctx.set(SETTINGS.num_ctx)
    dialog.num_batch.set(SETTINGS.num_batch)
    dialog.temperature.set(SETTINGS.temperature)
    dialog.think.set(SETTINGS.think)
    dialog.save()
    assert not dialog.winfo_exists()
    with closing(Store.reader(app.store.path)) as reopened:
        assert model_settings.Settings.from_store(reopened) == SETTINGS
        assert reopened.get("llama") is False


def exercise(app, available, indexed, requests):
    check_model_settings(app)
    project_id = app.library.project("Cedar", "A synthetic desktop project")
    app.changed()

    assert app.import_button.cget("text") == "Import AI conversations"
    app.import_button.invoke()
    wait_for(app, lambda: not app.importing, "conversation import")
    assert {row["body"] for row in app.store.revisions()} == {PROMPT, REPLY}
    assert app.book.select() == str(app.find)
    wait_for(app, lambda: "3/3 passages indexed" in app.ai_status.cget("text"), "Nomic indexing")
    wait_for(app, lambda: "Unavailable" in app.jobs.generation.state, "generation outage")
    assert app.jobs.queue.totals()["pending"] == 2

    assert not app.store.find(QUERY)
    app.find.query.set(QUERY)
    wait_for(app, lambda: "Words + vectors" in app.find.summary.cget("text"), "semantic search")
    selected = app.find.selected()
    assert selected["body"] == PROMPT
    assert "Claude / Cedar planning / Turn 1" in app.find.meta.cget("text")
    check_transcript(app)

    app.ask_button.invoke()
    available.set()
    app.jobs.retry()
    wait_for(app, lambda: bool(app.library.proposals), "local model review suggestion")
    proposal, = app.library.proposals.values()
    assert proposal["title"] == TITLE and proposal["quote"] == PROMPT
    assert proposal["revision_id"] == selected["id"]
    assert proposal["engine"] == SETTINGS.model
    assert SETTINGS.model in app.review.provenance.cget("text")
    assert app.book.select() == str(app.review)
    assert app.review.queue.selection() == (proposal["id"],)
    assert not app.library.items
    assert requests == [(PROMPT, "Cedar", SETTINGS)]
    wait_for(app, lambda: "CPU fallback" in app.model_controls.warning.get(), "post-inference CPU warning")
    app.model_controls.open()
    dialog = app.model_controls.dialog
    wait_for(app, lambda: "CPU fallback" in dialog.placement.get(), "settings CPU warning")
    assert "VRAM" in dialog.placement.get()
    dialog.destroy()
    app.review.accept.invoke()
    item_id, = app.library.items

    indexed.clear()
    rid = app.store.capture("index-outage.md", "Routine local test of model outages.")
    app.jobs.invalidate(capture=True)
    wait_for(app, lambda: "Unavailable" in app.jobs.embedding.state, "embedding outage")
    wait_for(app, lambda: app.jobs.queue.totals()["complete"] == 3, "classification without Nomic")
    assert app.store.find("Routine local test")[0]["id"] == rid
    indexed.set()
    app.jobs.reindex()

    app.book.select(app.find)
    app.find.query.set(f'"{TITLE}"')
    wait_for(app, lambda: any(row["id"] == "i:" + item_id for row in app.find.rows), "item card")
    card_index = next(i for i, row in enumerate(app.find.rows) if row["id"] == "i:" + item_id)
    app.find.list.selection_set(str(card_index))
    app.root.update()
    assert app.file_button.cget("text") == "Open project"
    app.file_button.invoke()
    assert app.book.select() == str(app.projects)
    assert app.projects.projects.selection() == (project_id,)
    assert app.projects.items.selection() == (item_id,)

    app.show_ask()
    app.ask.query.set("What command palette did we consider for Cedar?")
    claim = dict(text="We considered adding a command palette.", quote="add a command palette", source=1)
    answering, release = Event(), Event()

    def respond(*_args, **_kwargs):
        answering.set()
        assert release.wait(10), "The question worker was not released"
        return [claim]

    with patch("engram.questions.answer_model.answer", side_effect=respond) as answer:
        try:
            app.ask.send.invoke()
            wait_for(app, answering.is_set, "question generation")
            app.model_controls.open()
            dialog = app.model_controls.dialog
            wait_for(app, lambda: "VRAM" in dialog.placement.get(), "placement during generation")
            dialog.destroy()
        finally:
            release.set()
        wait_for(app, lambda: f"{SETTINGS.model} is using CPU" in app.ask.status.get(), "question CPU warning")
    assert app.ask.history[-1][1] == claim["text"]
    assert answer.call_args.kwargs["settings"] == SETTINGS

    quote = "A legacy proposal saved before the model switch."
    revision = app.store.capture("legacy.md", quote)
    app.library.queue_local(revision, [dict(quote=quote, title="Legacy proposal", kind="idea", state="suggested",
                                            project_id=None)], model="previous:8b")
    app.library.rebuild()
    app.review.refresh()
    assert "previous:8b" in app.review.provenance.cget("text")


def run():
    with TemporaryDirectory() as folder:
        home = Path(folder)
        source = home / "conversations.json"
        write_export(source)
        original = source.read_bytes()
        available, indexed = Event(), Event()
        indexed.set()
        requests = []

        def embeddings(texts, *, query=False):
            if not indexed.is_set():
                raise local_model.ModelUnavailable("Nomic is unavailable")
            return embed(texts, query=query)

        def classify(settings, _system, content, *_args, **_kwargs):
            if not available.is_set():
                raise local_model.ModelUnavailable("Generation is unavailable")
            context = json.loads(content)
            passage = next((p for p in context["passages"] if p["status"] == "NEW" and p["text"] == PROMPT), None)
            if passage is None:
                return {"proposals": []}
            project = context["projects"][0]
            requests.append((passage["text"], project["name"], settings))
            return {"proposals": [dict(title=TITLE, category="idea", project=project["id"],
                action="create", target="none",
                evidence=[dict(passage=passage["id"], quote=PROMPT, role="proposal")])]}

        with closing(Store(home / "app" / "engram.sqlite")) as store:
            store.set("llama", False)
        with patch("engram.windows.on_battery", return_value=False), \
                patch("engram.windows.heavy_load", return_value=False), \
                patch.object(local_model, "embed", side_effect=embeddings), \
                patch.object(local_model, "chat", side_effect=classify), \
                patch.object(local_model, "installed_models", return_value=[SETTINGS.model, model_settings.DEFAULT.model]), \
                patch.object(local_model, "model_status") as model_status, \
                patch("engram.app.filedialog.askopenfilename", return_value=str(source)) as picker, \
                patch("engram.app.messagebox.showinfo") as info, \
                patch("engram.app.messagebox.showwarning") as warning, \
                patch("engram.app.messagebox.showerror") as error:
            def placement(model):
                if model == SETTINGS.model and requests:
                    return f"{model} · 80% GPU · CPU fallback · 5.0 GiB VRAM · 4096 ctx", True
                return f"{model} · 100% GPU · 6.1 GiB VRAM · 8192 ctx", False

            model_status.side_effect = placement
            root = tk.Tk()
            root.withdraw()
            app = App(root, home / "app", shell=False, local_ai=True)

            def raise_callback_error(kind, value, traceback):
                raise value.with_traceback(traceback)

            root.report_callback_exception = raise_callback_error
            try:
                exercise(app, available, indexed, requests)
                picker.assert_called_once()
                info.assert_called_once()
                assert info.call_args.args[0] == "Conversation import"
                assert "Messages added 2" in info.call_args.args[1]
                warning.assert_not_called()
                error.assert_not_called()
                assert source.read_bytes() == original
            finally:
                app.close()
                app.jobs.pool.shutdown(wait=True)
                app.model_controls.pool.shutdown(wait=True)
                app.pool.shutdown(wait=True)
            root = tk.Tk()
            root.withdraw()
            reopened = App(root, home / "app", shell=False)
            try:
                reopened.model_controls.open()
                dialog = reopened.model_controls.dialog
                assert dialog.model.get() == SETTINGS.model
                assert int(dialog.num_ctx.get()) == SETTINGS.num_ctx
                assert int(dialog.num_batch.get()) == SETTINGS.num_batch
                assert float(dialog.temperature.get()) == SETTINGS.temperature
                assert dialog.think.get() == SETTINGS.think
                assert not reopened.store.get("background_ai_paused", False)
            finally:
                reopened.close()
    print("Desktop AI settings, CPU warning, import, vector search, transcript, review, and item card passed")


if __name__ == "__main__":
    run()
