"""Evaluate offline rules or local model proposals. Print aggregate results only."""
import argparse
import json
from pathlib import Path
from statistics import median
from time import perf_counter
import tracemalloc

from . import local_model, model_settings
from .interpret import propose
from .search import rank

FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/trial.json"


def evaluate(data, split="eval", *, live=False):
    classify = local_model.suggest if live else propose
    notes = [n for n in data["notes"] if n["split"] == split]
    ids = [n["id"] for n in notes]
    texts = [n["text"] for n in notes]
    queries = [q for q in data["queries"] if q["target"] in ids]
    if not notes or len(set(ids)) != len(notes):
        raise ValueError("Expected distinct labeled notes for this split")
    expected = found = filed = right = kind_and_project = commitments = count = 0
    times = []
    tracemalloc.start()
    try:
        for note in notes:
            labels = list(note["items"])
            if any(not it["anchor"] or it["anchor"] not in note["text"] for it in labels):
                raise ValueError("Every label needs a verbatim anchor")
            expected += len(labels)
            start = perf_counter()
            proposals = classify(note["text"], data["projects"])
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
    return dict(split=split, classifier=model_settings.DEFAULT.model if live else "rules",
                notes=len(notes), queries=len(queries), top3=hits,
                expected=expected, proposals=count, found=found, filed=filed, correct_project=right,
                correct_kind_and_project=kind_and_project, tentative_promoted=commitments,
                median_propose_ms=round(median(times), 3),
                peak_python_kib=round(peak / 1024))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=FIXTURE)
    parser.add_argument("--split", choices=("tune", "eval"), default="eval")
    parser.add_argument("--live", action="store_true", help="Use local Ollama for classification only.")
    args = parser.parse_args()
    data = json.loads(args.dataset.read_text(encoding="utf-8-sig"))
    try:
        print(json.dumps(evaluate(data, args.split, live=args.live), indent=2))
    except local_model.ModelError as error:
        parser.exit(1, f"Local classification could not finish: {error}\n")


if __name__ == "__main__":
    main()
