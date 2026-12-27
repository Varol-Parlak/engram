"""Live Ask release probes using only disposable synthetic records."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from engram import intelligence, questions
from engram.library import Library
from engram.search import fold
from engram.store import Store


def run():
    rows = []
    with TemporaryDirectory() as tmp, closing(Store(Path(tmp) / "engram.sqlite")) as store:
        library = Library(store)
        pid = library.project("Cedar")
        def add(name, text, kind, state, date, speaker="user"):
            rid = store.capture(name, text, speaker=speaker, written=date, uncertain=False)
            key = library.manual(text, kind, state, pid, revision_id=rid, quote=text)
            return key, rid

        def ask(stage, question, required=(), value=""):
            intelligence.synchronize(intelligence.vector_path(store), intelligence.snapshot(library), limit=None)
            started = perf_counter()
            result = questions.respond(store.path, question, project=pid)
            claims = result["claims"]
            refs = [ref for claim in claims for ref in claim["citations"]]
            evidence = [result["sources"][c["source"] - 1] for c in refs]
            ids = {e["revision_id"] for e in evidence}
            valid = all(c["quote"] in e["text"] for c, e in zip(refs, evidence))
            supported = (set(required) <= ids and fold(value) in fold(" ".join(c["text"] for c in claims))
                         if required else not claims and result.get("generation_available") is True)
            rows.append(dict(stage=stage, question=question, passed=valid and supported,
                             seconds=round(perf_counter()-started, 3), claims=claims, error=result["error"]))

        idea, proposal = add("a", "I suggest basalt for the Cedar courtyard.", "solution",
                             "suggested", "2026-03-01", "assistant")
        choice = "Which material did I choose for the Cedar courtyard?"
        ask("proposal", choice)
        ask("speaker", "What did the assistant suggest for the Cedar courtyard?", [proposal], "basalt")
        first, rid = add("b", "I chose basalt for the Cedar courtyard.", "decision", "decided", "2026-03-03")
        library.link(first, idea, "adopts", project_id=pid, evidence=library.items[first]["evidence"])
        ask("adopted", choice, [rid], "basalt")
        second, newer = add("c", "We replaced basalt with slate for the Cedar courtyard.",
                            "decision", "decided", "2026-03-05")
        library.link(second, first, "supersedes", project_id=pid, evidence=library.items[second]["evidence"])
        ask("reversed", "What is the current Cedar courtyard material?", [newer], "slate")
        library.forget(item_id=second)
        library.rebuild()
        ask("forgotten", "Which type of slate did I choose for the Cedar courtyard?")
        _, a = add("d", "The Cedar north kiln ran for 42 minutes.", "fact", "mentioned", "2026-04-03")
        _, b = add("e", "The Cedar south kiln ran for 34 minutes.", "fact", "mentioned", "2026-04-03")
        ask("difference", "What is the difference in running time between the Cedar north and south kilns?",
            [a, b], "8")
        ask("fark", "Cedar kuzey ve güney fırınlarının çalışma süresi farkı kaç dakika?", [a, b], "8")
    return rows


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
