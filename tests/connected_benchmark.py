"""Live Ask release probes using only disposable synthetic records."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from engram import intelligence, questions
from engram.search import fold
from engram.store import Store


def run():
    rows = []
    with TemporaryDirectory() as tmp, closing(Store(Path(tmp) / "engram.sqlite")) as store:
        def add(name, text, date, speaker="user"):
            return store.capture(name, text, speaker=speaker, written=date, uncertain=False)

        def ask(stage, question, required=(), value=""):
            intelligence.synchronize(intelligence.vector_path(store), intelligence.snapshot(store), limit=None)
            started = perf_counter()
            result = questions.respond(store.path, question)
            claims = result["claims"]
            refs = [ref for claim in claims for ref in claim["citations"]]
            evidence = [result["sources"][c["source"] - 1] for c in refs]
            ids = {e["revision_id"] for e in evidence}
            valid = all(c["quote"] in e["text"] for c, e in zip(refs, evidence))
            supported = (set(required) <= ids and fold(value) in fold(" ".join(c["text"] for c in claims))
                         if required else not claims and result.get("generation_available") is True)
            rows.append(dict(stage=stage, question=question, passed=valid and supported,
                             seconds=round(perf_counter() - started, 3), claims=claims, error=result["error"]))

        proposal = add("a", "I suggest basalt for the Cedar courtyard.", "2026-03-01", "assistant")
        choice = "Which material did I choose for the Cedar courtyard?"
        ask("proposal", choice)
        ask("speaker", "What did the assistant suggest for the Cedar courtyard?", [proposal], "basalt")
        rid = add("b", "I chose basalt for the Cedar courtyard.", "2026-03-03")
        ask("adopted", choice, [rid], "basalt")
        a = add("d", "The Cedar north kiln ran for 42 minutes.", "2026-04-03")
        b = add("e", "The Cedar south kiln ran for 34 minutes.", "2026-04-03")
        ask("difference", "What is the difference in running time between the Cedar north and south kilns?",
            [a, b], "8")
        ask("fark", "Cedar kuzey ve güney fırınlarının çalışma süresi farkı kaç dakika?", [a, b], "8")
    return rows


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
