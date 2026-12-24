"""Read a single approved project parent off the UI thread. Apply changes in short batches."""
from dataclasses import dataclass, field
import json
import os
from pathlib import Path

from . import catalog, git_history, scanner
from .store import digest


def validate(parent, home, roots):
    folder = Path(parent).resolve(strict=True)
    if not folder.is_dir() or folder == folder.parent:
        raise ValueError("Choose a parent folder of projects.")
    for path in (home, *roots):
        other = Path(path).resolve()
        if folder.is_relative_to(other) or other.is_relative_to(folder):
            raise ValueError("Choose a folder separate from Engram storage and note folders.")
    return str(folder)


@dataclass
class Scan:
    folders: list = field(default_factory=list)
    problems: list = field(default_factory=list)
    created: int = 0
    documents: int = 0
    commits: int = 0
    changed_heads: int = 0


def discover(root, exclusions, stopped=None):
    """Only look at direct children. Settings and library mutations stay on the caller's thread."""
    scan = Scan()
    parent = Path(root)
    patterns = scanner._exclusion_patterns(exclusions)

    def excluded(path):
        parts = Path(os.path.normcase(path.relative_to(parent))).parts
        return any(scanner._matches(parts, pattern) for pattern in patterns)

    try:
        if parent.resolve(strict=True) != parent:
            raise ValueError("Project parent moved")
        for entry in catalog.local_projects(parent):
            if stopped and stopped.is_set():
                break
            folder = parent / entry["folder"]
            if excluded(folder):
                continue
            try:
                info = folder.lstat()
                if scanner._is_link(info) or scanner._attributes(info) & scanner._OFFLINE:
                    continue
                doc = catalog.readme(parent, folder.name, excluded=excluded)
            except (OSError, RuntimeError, ValueError):
                scan.problems.append(f"{folder.name} · Project or README unavailable")
                doc = None
            commits = []
            if not excluded(folder / ".git") and not excluded(folder / ".git" / "HEAD"):
                try:
                    commits = git_history.recent_commits(folder)
                except (OSError, ValueError):
                    scan.problems.append(f"{folder.name} · Git history unavailable")
            scan.folders.append((folder, doc, commits))
    except (OSError, ValueError, RuntimeError):
        scan.problems.append("Project folder unavailable. Check the approved location.")
    return scan


def apply_updates(library, scan):
    """Yield between captures. A stable binding survives user edits and respects undo."""
    store = library.store
    for folder, doc, commits in scan.folders:
        token = "project-folder:" + digest(os.path.normcase(folder))
        pid = store.get(token)
        if not pid:
            matches = catalog.matches_for(library, folder.name)
            if len(matches) > 1:
                scan.problems.append(f"{folder.name} · More than one matching project")
                continue
            if matches:
                pid = matches[0]["id"]
            else:
                # A README is revision evidence. Never copy it into a permanent user field.
                pid = library.project(folder.name)
                scan.created += 1
            store.set(token, pid)
        if pid not in library.projects:
            continue
        root = "project:" + pid
        observed = [entry["sha"] for entry in commits]
        key = "observed-head:" + pid
        previous = store.get(key)
        # Initial snapshots provide context. Reassess only after a bound project with open work changes.
        assess = previous is not None and any(item["project_id"] == pid and item["kind"] == "task"
                                               and item["state"] == "open" for item in library.items.values())
        head = None
        if assess and previous and observed and observed[0] not in previous and previous[0] in observed:
            if not store.db.execute("SELECT 1 FROM sources WHERE path=?", (f"git://{pid}/{observed[0]}",)).fetchone():
                head = observed[0]

        def save_head(db):
            db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(observed)))

        if doc and doc[1].strip():
            path, body, written = doc
            if store.capture(path, body, root=root, speaker="reference", written=written,
                             assess_reference=assess and head is None):
                scan.documents += 1
        yield
        for commit in reversed(commits):
            if pid not in library.projects:
                break
            sha = commit["sha"]
            path = f"git://{pid}/{sha}"
            if store.db.execute("SELECT 1 FROM sources WHERE path=?", (path,)).fetchone():
                continue
            body = f"{sha[:12]} {commit['subject']}"
            if store.capture(path, body, root=root, speaker="reference",
                             written=commit["written"], uncertain=False, assess_reference=sha == head,
                             on_capture=save_head if sha == head else None):
                scan.commits += 1
            yield
        if pid in library.projects and previous != observed:
            if store.get(key) != observed:
                store.set(key, observed)
            scan.changed_heads += 1
