"""Verify retrieval, answer generation and the evidence link in a temporary library."""
import argparse
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from engram.web_server import EngramWebServer


def run(live=False):
    text = "We decided to use a copper roof for the Cedar greenhouse."
    claim = dict(text="The Cedar greenhouse will have a copper roof.", kind="fact", citations=[dict(quote="a copper roof", source=1)])
    with TemporaryDirectory() as work, patch("engram.windows.on_battery", return_value=True), (
        nullcontext() if live else patch("engram.questions.answer_model.answer", return_value=[claim])
    ), (nullcontext() if live else patch("engram.local_model.chat", return_value={})):
        with EngramWebServer(Path(work), background=False) as server:
            app = server.service
            rid = app._run(lambda: app.store.capture("idea.md", text))
            response = app.ask_question("Which roof material was chosen for the Cedar greenhouse?")
            assert response["claims"], response["error"]
            answer = response["claims"][0]
            assert "copper" in answer["text"].lower()
            source = response["sources"][answer["citations"][0]["source"] - 1]
            assert source["revision_id"] == rid
            assert answer["citations"][0]["quote"] in app.get_evidence(rid)["body"]
            assert app.get_state()["revisions_count"] == 1
    print("Question, cited answer and source lookup passed", "(live)" if live else "(mocked)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    run(parser.parse_args().live)
