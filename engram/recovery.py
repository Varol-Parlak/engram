"""Daily snapshots and checked recovery for the local Engram store."""
from contextlib import closing
from datetime import datetime, timezone
from itertools import zip_longest
import os
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from .store import Store, restore, validate
from .library import Library
from .intelligence import discard


def daily_backup(store: Store, folder: Path) -> Path:
    """Keep the seven newest daily snapshots, writing only after a change."""
    folder = Path(folder)
    day = datetime.now(timezone.utc).date().isoformat()
    destination = folder / f"engram-{day}.db"
    live = store.path.resolve()
    backups = sorted(path for path in folder.glob("engram-*.db")
                     if re.fullmatch(r"engram-\d{4}-\d{2}-\d{2}\.db", path.name)
                     and path.is_file() and not path.is_symlink() and path.resolve() != live)
    latest = backups[-1] if backups else None
    damaged = None
    if latest is not None:
        try:
            with closing(sqlite3.connect(latest.resolve().as_uri() + "?mode=ro", uri=True)) as previous:
                validate(previous)
                unchanged = latest.name >= destination.name or all(
                    old == new for old, new in zip_longest(previous.iterdump(), store.db.iterdump())
                )
        except (sqlite3.DatabaseError, ValueError):
            damaged = latest
        else:
            if unchanged:
                destination = latest
    if damaged is not None or destination != latest:
        store.backup(destination)
        if damaged is not None:
            backups.remove(damaged)
            if damaged != destination:
                damaged.unlink(missing_ok=True)
        if destination not in backups:
            backups.append(destination)
    for old in sorted(backups)[:-7]:
        old.unlink(missing_ok=True)
    return destination


def restore_checked(store: Store, backup: Path) -> None:
    """Restore validated data and require new approval before monitoring folders."""
    path = store.path
    if Path(backup).resolve() == path.resolve():
        raise ValueError("Choose a backup separate from the live library.")
    with TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / "restored.db"
        restore(backup, staged, local=store)
        with closing(Store(staged)) as recovered:
            try:
                for (value,) in recovered.db.execute("SELECT value FROM settings"):
                    json.loads(value)
                library = Library(recovered)

                def verify(proof):
                    exact = library._evidence(proof["revision_id"], proof["quote"], start=proof.get("start"),
                                              end=proof.get("end"), role=proof.get("role", "statement"))
                    if proof.get("span_id", exact["span_id"]) != exact["span_id"]:
                        raise ValueError("Invalid evidence identity")

                for item in [*library.items.values(), *library.proposals.values()]:
                    library._validate(item)
                    for proof in item.get("evidence", [item]):
                        verify(proof)
                for link in getattr(library, "relationships", {}).values():
                    for proof in link["evidence"]:
                        verify(proof)
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise ValueError("The backup contains invalid settings, changes or evidence.") from exc
            for key, value in {"roots": [], "project_root": "", "paused": True, "startup": False,
                               "views": None, "hints": False}.items():
                recovered.set(key, value)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        store.backup(path.with_name(f"{path.stem}.pre-restore-{stamp}.db"))
        discard(store)
        store.close()
        try:
            os.replace(staged, path)
        finally:
            Store.__init__(store, path)
            from .intelligence import prune_excluded
            prune_excluded(store)
