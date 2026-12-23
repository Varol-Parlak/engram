"""Portable, data-only snapshots of saved revisions and library organization."""
import json
import os
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

from . import views
from .library import Library


def _safe_parent(parent: Path, store) -> Path:
    chosen = Path(parent)
    if not chosen.is_dir():
        raise ValueError("Choose an existing export folder.")

    resolved = chosen.resolve(strict=True)
    chosen_paths = {Path(os.path.abspath(chosen)), resolved}
    for protected in [store.path.parent, *map(Path, store.get("roots", []))]:
        protected_paths = {Path(os.path.abspath(protected)), protected.resolve()}
        if any(a.is_relative_to(b) or b.is_relative_to(a)
               for a in chosen_paths for b in protected_paths):
            raise ValueError("Choose an export folder separate from Engram data and approved folders.")
    return resolved


def _write(path: Path, data: str) -> None:
    with path.open("xb") as stream:
        stream.write(data.encode("utf-8"))


def _json(path: Path, data) -> None:
    _write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _write_snapshot(folder: Path, library, sources, revisions) -> None:
    originals = folder / "Originals"
    originals.mkdir()
    metadata = []
    for number, revision in enumerate(revisions, start=1):
        body_file = f"Originals/{number:08d}.txt"
        fields = dict(revision)
        _write(folder / body_file, fields.pop("body"))
        metadata.append(dict(fields, body_file=body_file))
    _json(folder / "revisions.json", dict(sources=sources, revisions=metadata))
    _json(folder / "library.json", dict(projects=library.projects, items=library.items,
                                      pending_reviews=library.proposals))
    _json(folder / "changes.json", dict(events=library.events,
                                      disabled_event_sequences=sorted(library.disabled)))
    views.generate(folder / "Views", library.projects, library.items)
    _write(folder / "README.txt", """Engram library export, format 1

Originals contains the exact UTF-8 text of each saved revision.
revisions.json maps those files to revision IDs and source metadata.
library.json contains projects, items, pending reviews and their evidence.
changes.json contains the recorded changes, including undone actions.
Views contains generated Markdown for accepted projects and ideas.
""")


def export_library(library: Library, parent: Path) -> Path:
    """Write a new export directory under an existing, separate parent."""
    store = library.store
    parent = _safe_parent(parent, store)

    # Read the organization and capture records from the same SQLite snapshot.
    store.db.execute("SAVEPOINT engram_export")
    try:
        snapshot = Library(store)
        sources = [dict(row) for row in store.db.execute("SELECT * FROM sources ORDER BY rowid")]
        revisions = store.db.execute("SELECT * FROM revisions ORDER BY rowid").fetchall()
    finally:
        store.db.execute("RELEASE engram_export")

    # Windows can publish a directory in a single rename that refuses replacement.
    # Elsewhere reserve a unique name up front and write the README last.
    staging = os.name == "nt"
    prefix = ".engram-export-" if staging else "Engram-export-"
    folder = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    try:
        _write_snapshot(folder, snapshot, sources, revisions)
        if staging:
            target = parent / f"Engram-export-{uuid4().hex}"
            folder.rename(target)
            return target
        return folder
    except BaseException:
        shutil.rmtree(folder)
        raise
