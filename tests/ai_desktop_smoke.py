"""Run with python -m tests.ai_desktop_smoke on Windows with Tk."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import tkinter as tk
from unittest.mock import patch

from engram import local_model
from engram.app import App


PROMPT = "Maybe add a command palette to Cedar."
REPLY = "A keyboard shortcut could open it."
QUERY = "navigation aid"
TITLE = "Command palette"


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
    raise TimeoutError(f"Timed out waiting for {description}: {app.ai_status.cget('text')}")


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


def exercise(app, suggestion):
    project_id = app.library.project("Cedar", "A synthetic desktop project")
    app.changed()
    suggestion.return_value = [dict(quote=PROMPT, title=TITLE, kind="idea", state="suggested",
                                    project_id=project_id)]

    assert app.import_button.cget("text") == "Import AI conversations"
    app.import_button.invoke()
    wait_for(app, lambda: not app.importing, "conversation import")
    assert {row["body"] for row in app.store.revisions()} == {PROMPT, REPLY}
    assert app.book.select() == str(app.find)
    wait_for(app, lambda: "3/3 passages indexed" in app.ai_status.cget("text"), "Nomic indexing")

    assert not app.store.find(QUERY)
    app.find.query.set(QUERY)
    wait_for(app, lambda: "Words + vectors" in app.find.summary.cget("text"), "semantic search")
    selected = app.find.selected()
    assert selected["body"] == PROMPT
    assert "Claude / Cedar planning / Turn 1" in app.find.meta.cget("text")
    check_transcript(app)

    app.ask_button.invoke()
    wait_for(app, lambda: bool(app.library.proposals), "Llama review suggestion")
    proposal, = app.library.proposals.values()
    assert proposal["title"] == TITLE and proposal["quote"] == PROMPT
    assert proposal["revision_id"] == selected["id"]
    assert app.book.select() == str(app.review)
    assert app.review.queue.selection() == (proposal["id"],)
    assert not app.library.items
    suggestion.assert_called_once_with(PROMPT, [app.library.projects[project_id]])
    app.review.accept.invoke()
    item_id, = app.library.items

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


def run():
    with TemporaryDirectory() as folder:
        home = Path(folder)
        source = home / "conversations.json"
        write_export(source)
        original = source.read_bytes()
        with patch("engram.windows.on_battery", return_value=False), \
                patch("engram.windows.heavy_load", return_value=False), \
                patch.object(local_model, "embed", side_effect=embed), \
                patch.object(local_model, "suggest") as suggestion, \
                patch("engram.app.filedialog.askopenfilename", return_value=str(source)) as picker, \
                patch("engram.app.messagebox.showinfo") as info, \
                patch("engram.app.messagebox.showwarning") as warning, \
                patch("engram.app.messagebox.showerror") as error:
            root = tk.Tk()
            root.withdraw()
            app = App(root, home / "app", shell=False, local_ai=True)

            def raise_callback_error(kind, value, traceback):
                raise value.with_traceback(traceback)

            root.report_callback_exception = raise_callback_error
            try:
                exercise(app, suggestion)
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
                app.pool.shutdown(wait=True)
    print("Desktop AI import, vector search, transcript, review, and item card passed")


if __name__ == "__main__":
    run()
