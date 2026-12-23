"""Calibrate local Ollama retrieval on Engram's invented trial fixture."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from . import intelligence, local_model
from .benchmark import FIXTURE
from .library import Library
from .search import SearchIndex
from .store import Store


def evaluate(data):
    notes = data["notes"]
    queries = data["queries"]
    top3 = dict(keyword=0, concept=0, hybrid=0)
    timings = {name: [] for name in top3}
    queries_with_vector_candidates = 0
    with TemporaryDirectory(prefix="engram-calibration-") as directory, closing(
        Store(Path(directory) / "engram.sqlite")
    ) as store:
        library = Library(store)
        for project in data["projects"]:
            library.project(project["name"], project["description"], project["aliases"])
        revisions = {
            note["id"]: store.capture(f"trial-{number}.txt", note["text"], root=f"trial-{number}")
            for number, note in enumerate(notes)
        }
        path = intelligence.vector_path(store)
        start = perf_counter()
        coverage = intelligence.synchronize(path, intelligence.snapshot(library), limit=None)
        index_ms = 1000 * (perf_counter() - start)
        if not coverage["indexed"]:
            raise local_model.ModelError("No trial chunks were embedded.")
        with closing(sqlite3.connect(path)) as db:
            dimensions = [size for (size,) in db.execute(
                "SELECT DISTINCT length(vector) / 4 FROM chunks WHERE vector IS NOT NULL ORDER BY 1"
            )]

        store.rebuild()
        concept_index = store.index
        keyword_index = SearchIndex(semantic=False)
        for key, (_, _, passage) in store.locations.items():
            keyword_index.add(key, passage)

        for case in queries:
            query, target = case["query"], revisions[case["target"]]
            store.index = keyword_index
            start = perf_counter()
            keyword = store.find(query, limit=3)
            timings["keyword"].append(1000 * (perf_counter() - start))

            store.index = concept_index
            start = perf_counter()
            concept = intelligence.search_results(library, query)[:3]
            timings["concept"].append(1000 * (perf_counter() - start))

            start = perf_counter()
            vectors = intelligence.lookup(path, query)
            hybrid = intelligence.search_results(library, query, semantic=vectors)[:3]
            timings["hybrid"].append(1000 * (perf_counter() - start))
            queries_with_vector_candidates += bool(vectors)
            for name, hits in (("keyword", keyword), ("concept", concept), ("hybrid", hybrid)):
                top3[name] += any(row["id"] == target for row in hits)

    return {
        "dataset": "invented trial fixture",
        "notes": len(notes),
        "project_cards": len(library.projects),
        "queries": len(queries),
        "top3": top3,
        "median_query_ms": {name: round(median(times), 3) for name, times in timings.items()},
        "index_ms": round(index_ms, 3),
        "embedding_model": local_model.EMBED_MODEL,
        "embedding_dimensions": dimensions,
        "coverage": coverage,
        "queries_with_vector_candidates": queries_with_vector_candidates,
        "method": {
            "corpus": "Both trial splits are searchable. The fixture was used to tune concept matching.",
            "keyword": "Live Store passage index with bilingual concepts disabled.",
            "concept": "Engram search with bilingual concepts and project cards.",
            "hybrid": "Engram search with project cards and cosine ranks from local Ollama embeddings.",
            "top3": "Queries whose target revision was among the first three results.",
            "timing": "Query times exclude index building and include Ollama lookup for hybrid.",
        },
    }


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=f"Requires a running local Ollama with {local_model.EMBED_MODEL} installed. "
               "Creates a temporary library and prints an aggregate JSON report.",
    )
    parser.parse_args()
    try:
        result = evaluate(json.loads(FIXTURE.read_text(encoding="utf-8-sig")))
    except local_model.ModelError as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
