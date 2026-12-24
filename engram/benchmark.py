"""Compare historical rules, legacy Qwen and current classification on the original fixture."""
import argparse
from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
import tracemalloc

from . import local_model, model_settings
from .interpret import propose
from .search import rank

FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/trial.json"


def _current(text, projects):
    from . import classifier
    from .library import Library
    from .store import Store

    with TemporaryDirectory() as folder, closing(Store(Path(folder) / "benchmark.sqlite")) as store:
        library = Library(store)
        external = {library.project(p["name"], p.get("description", ""), p.get("aliases", [])): p["id"]
                    for p in projects}
        rid = store.capture("trial.md", text)
        _, context = library.prompt(rid)
        proposals = classifier.suggest(context)
        library.queue_local(rid, proposals, context=context, review_only=True)
        return [dict(p, project_id=external.get(p["project_id"])) for p in library.proposals.values()]


def evaluate(data, split="eval", *, live=False, current=False):
    from .classifier import PROMPT_VERSION
    classify = _current if current else local_model.suggest if live else propose
    notes = [n for n in data["notes"] if n["split"] == split]
    ids = [n["id"] for n in notes]
    texts = [n["text"] for n in notes]
    queries = [q for q in data["queries"] if q["target"] in ids]
    if not notes or len(set(ids)) != len(notes):
        raise ValueError("Expected distinct labeled notes for this split")
    expected = found = filed = right = kind_and_project = commitments = count = 0
    times, failed = [], 0
    tracemalloc.start()
    try:
        for note in notes:
            labels = list(note["items"])
            if any(not it["anchor"] or it["anchor"] not in note["text"] for it in labels):
                raise ValueError("Every label needs a verbatim anchor")
            expected += len(labels)
            start = perf_counter()
            try:
                proposals = classify(note["text"], data["projects"])
            except local_model.ModelUnavailable:
                raise
            except local_model.ModelError:
                if not current:
                    raise
                failed += 1
                proposals = []
            times.append(1000 * (perf_counter() - start))
            count += len(proposals)
            for p in proposals:
                if not p["quote"] or p["quote"] not in note["text"]:
                    raise ValueError("Proposal without exact evidence")
                matches = [it for it in labels if it["anchor"] in p["quote"]]
                # A previous correct classification must not hide a later unsafe one.
                if p["state"] in {"open", "done", "decided"} and any(
                        it["tentative"] and it["anchor"] in p["quote"] for it in note["items"]):
                    commitments += 1
                label = next((it for it in matches if it["kind"] == p["kind"]), None)
                if p["project_id"] is not None:
                    filed += 1
                    right += int(any(it["project_id"] == p["project_id"] for it in matches))
                    kind_and_project += int(bool(label and label["project_id"] == p["project_id"]))
                if label:
                    found += 1
                    labels.remove(label)
        hits = {}
        for semantic, name in [(False, "keyword"), (True, "concept")]:
            hits[name] = sum(ids.index(q["target"]) in rank(q["query"], texts, semantic=semantic)[:3]
                             for q in queries)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return dict(split=split, classifier=model_settings.DEFAULT.model if live or current else "rules",
                prompt=PROMPT_VERSION if current else "a712240",
                settings=asdict(model_settings.DEFAULT) if live or current else {},
                dataset=sha256(json.dumps(data, sort_keys=True).encode()).hexdigest(), failed=failed,
                notes=len(notes), queries=len(queries), top3=hits,
                expected=expected, proposals=count, found=found, filed=filed, correct_project=right,
                correct_kind_and_project=kind_and_project, tentative_promoted=commitments,
                median_propose_ms=round(median(times), 3),
                p95_propose_ms=round(sorted(times)[ceil(.95 * len(times)) - 1], 3),
                peak_python_kib=round(peak / 1024))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=FIXTURE)
    parser.add_argument("--split", choices=("tune", "eval"), default="eval")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="Run the legacy local-model baseline.")
    mode.add_argument("--current", action="store_true", help="Use the current classifier in disposable libraries.")
    args = parser.parse_args()
    data = json.loads(args.dataset.read_text(encoding="utf-8-sig"))
    try:
        print(json.dumps(evaluate(data, args.split, live=args.live, current=args.current), indent=2))
    except local_model.ModelError as error:
        parser.exit(1, f"Local classification could not finish: {error}\n")


if __name__ == "__main__":
    main()
