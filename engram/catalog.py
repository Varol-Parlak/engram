"""One-time project discovery. No recursive scans, source code or credentials."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import stat
import sys

from .library import Library
from .search import fold
from .store import Store
from .views import generate


def local_projects(parent):
    for path in sorted(Path(parent).iterdir()):
        if path.name.startswith(".") or not path.is_dir() or path.is_symlink() or path.is_junction():
            continue
        yield dict(name=path.name, folder=path.name)


def readme(parent, name):
    base = Path(parent).resolve(strict=True)
    directory = base / name
    if (not directory.is_relative_to(base) or directory.resolve() != directory
            or ".." in Path(name).parts or directory.is_symlink() or directory.is_junction()):
        raise ValueError("Invalid project directory")
    for filename in ("README.md", "README.txt", "README"):
        path = directory / filename
        if not path.is_file():
            continue
        info = path.lstat()
        if (getattr(info, "st_file_attributes", 0) & (stat.FILE_ATTRIBUTE_REPARSE_POINT |
                stat.FILE_ATTRIBUTE_OFFLINE | getattr(stat, "FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS", 0x400000))
                or info.st_size > 2_000_000 or path.resolve().parent != directory):
            raise ValueError("Unavailable or oversized README")
        return (path, path.read_bytes().decode("utf-8-sig"),
                datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat())
    return None


def import_projects(library, parent, entries=None):
    """Create project cards without replacing user edits. Snapshot README files as reference text."""
    result = dict(created=0, existing=0, documents=0, skipped=0)
    for entry in local_projects(parent) if entries is None else entries:
        name = entry["name"].strip()
        aliases = entry.get("aliases", [])
        names = {fold(n) for n in [name, *aliases]}
        matches = [p for p in library.projects.values() if any(
            fold(n) in names for n in [p["name"], *p["aliases"]])]
        if len(matches) > 1 or not name:
            result["skipped"] += 1
            continue
        doc = None
        if entry.get("folder"):
            try:
                doc = readme(parent, entry["folder"])
            except (OSError, ValueError):
                result["skipped"] += 1
        if matches:
            pid = matches[0]["id"]
            result["existing"] += 1
        else:
            summary = entry.get("description") or ""
            if not summary and doc:
                summary = next((line.strip()[:320] for line in doc[1].splitlines()
                                if len(line.strip()) >= 25 and not line.startswith(("#", "!", "<", "["))), "")
            pid = library.project(name, summary, aliases)
            result["created"] += 1
        if doc and doc[1].strip():
            path, body, written = doc
            rid = library.store.capture(str(path), body, root="project:" + pid, speaker="reference",
                                        written=written, origin=str(path), deduplicate_history=True)
            result["documents"] += int(bool(rid))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--manifest-stdin", action="store_true")
    args = parser.parse_args()
    entries = json.load(sys.stdin) if args.manifest_stdin else None
    store = Store(args.home / "engram.sqlite")
    try:
        library = Library(store)
        print(import_projects(library, args.directory, entries))
        generate(args.home / "Views", library.projects, library.items)
    finally:
        store.close()


if __name__ == "__main__":
    main()
