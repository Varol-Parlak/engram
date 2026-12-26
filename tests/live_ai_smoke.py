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
            app.save_project("Cedar")
            app.import_chat(str(export))
            assert app.get_state()["revisions_count"] == 2
            wait(app, lambda: "3/3 passages indexed" in app.get_state()["ai_status"])
            db = sqlite3.connect(app.vec_path)
            try:
                assert db.execute("SELECT COUNT(*) FROM chunks WHERE length(vector)=3072").fetchone()[0] == 3
            finally:
                db.close()
            search = app.search("karanlık", semantic=True)
            assert "vectors" in search["mode"], search["mode"]
            selected = next(hit for hit in search["results"] if hit["body"] == note)
            assert len(app.get_thread(selected["id"])["turns"]) == 2
            app.suggest_revision(selected["id"])
            wait(app, lambda: app.get_status()["ai_waiting"] == 0)
            assert not app.get_projects()["all_items"]
            proposals = app.get_review()["proposals"]
            assert all(p["quote"] in (note if p["speaker"] == "user" else "A night theme would help.")
                       for proposal in proposals for p in proposal["incoming"])
            failures = app.get_ai_failures()["failures"]
            assert any(p["revision_id"] == selected["id"] for proposal in proposals
                       for p in proposal["incoming"]), "Expected the user's idea to reach Review"
            assert all(f["reason"] and f["revision_id"] != selected["id"] for f in failures), failures
            print("Imported 2 ChatGPT messages, indexed 3 vectors, matched Turkish text, loaded both turns.")
            print("Local model proposals awaiting review:", len(proposals))
            for failure in failures:
                speaker = app.get_evidence(failure["revision_id"])["speaker"]
                print(f"Rejected {speaker} analysis (visible in Status): {failure['reason']}")


if __name__ == "__main__":
    run()
