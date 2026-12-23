"""One-time project discovery. No recursive scans, source code or credentials."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import stat
import sys

from .library import Library
from .search import fold
from .store import Store, sensitive
from .views import generate


def local_projects(parent):
    for path in sorted(Path(parent).iterdir()):
        if path.name.startswith(".") or not path.is_dir() or path.is_symlink() or path.is_junction():
            continue
        yield dict(name=path.name, folder=path.name)


def readme(parent, name, *, excluded=None):
    base = Path(parent).resolve(strict=True)
    directory = base / name
    if (not directory.is_relative_to(base) or directory.resolve() != directory
            or ".." in Path(name).parts or directory.is_symlink() or directory.is_junction()):
        raise ValueError("Invalid project directory")
    for filename in ("README.md", "README.txt", "README"):
        path = directory / filename
        if excluded and excluded(path):
            continue
        if not path.is_file():
            continue
        info = path.lstat()
        if (getattr(info, "st_file_attributes", 0) & (stat.FILE_ATTRIBUTE_REPARSE_POINT |
                stat.FILE_ATTRIBUTE_OFFLINE | getattr(stat, "FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS", 0x400000))
                or info.st_size > 2_000_000 or path.resolve().parent != directory):
            raise ValueError("Unavailable or oversized README")
        body = path.read_bytes().decode("utf-8-sig")
        after = path.lstat()
        if (info.st_ino, info.st_size, info.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
            raise ValueError("README changed during scan")
        return (path, body,
                datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat())
    return None


def matches_for(library, name, aliases=()):
    names = {fold(n) for n in [name, *aliases]}
    return [p for p in library.projects.values() if any(
        fold(n) in names for n in [p["name"], *p["aliases"]])]


def description(doc):
    if not doc or sensitive(doc[1]):
        return ""
    return next((line.strip()[:320] for line in doc[1].splitlines()
                 if len(line.strip()) >= 25 and not line.startswith(("#", "!", "<", "["))), "")


def import_projects(library, parent, entries=None):
    """Create project cards without replacing user edits. Snapshot README files as reference text."""
    result = dict(created=0, existing=0, documents=0, skipped=0)
    for entry in local_projects(parent) if entries is None else entries:
        name = entry["name"].strip()
        aliases = entry.get("aliases", [])
        matches = matches_for(library, name, aliases)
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
            summary = entry.get("description") or description(doc)
            pid = library.project(name, summary, aliases)
            result["created"] += 1
        if doc and doc[1].strip():
            path, body, written = doc
            rid = library.store.capture(str(path), body, root="project:" + pid, speaker="reference",
                                        written=written, origin=str(path))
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
