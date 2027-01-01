"""Optional live Ollama test. Only invented data enters the temporary profile."""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

from engram.web_server import EngramWebServer


def wait(app, done, timeout=170):
    start = monotonic()
    while not done():
        if monotonic() - start > timeout:
            raise TimeoutError(app.get_status())
        sleep(.1)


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
        with EngramWebServer(home / "data") as server:
            app = server.service
            app.import_chat(str(export))
            assert app.get_state()["revisions_count"] == 2
            wait(app, lambda: "2/2 passages indexed" in app.get_state()["ai_status"])
            db = sqlite3.connect(app.vec_path)
            try:
                assert db.execute("SELECT COUNT(*) FROM chunks WHERE vector IS NOT NULL").fetchone()[0] == 2
            finally:
                db.close()
            search = app.search("karanlık", semantic=True)
            assert "vectors" in search["mode"], search["mode"]
            selected = next(hit for hit in search["results"] if hit["body"] == note)
            assert len(app.get_thread(selected["id"])["turns"]) == 2
            print("Imported 2 ChatGPT messages, indexed 2 vectors, matched Turkish text, loaded both turns.")


if __name__ == "__main__":
    run()
