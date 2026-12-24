"""One-way Markdown views of the accepted organization state."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import string
from tempfile import NamedTemporaryFile
import unicodedata


_MANIFEST = ".engram-views.json"
_PAGE = re.compile(r"(?:Projects|Ideas)/[a-z0-9-]{1,48}-[a-f0-9]{24}\.md")
_DIGEST = re.compile(r"[a-f0-9]{64}")


class ViewUpdateCancelled(ValueError):
    """Personal edits were preserved and the generated pages were left alone."""


def _digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def _path_info(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"A views path points elsewhere: {path}")
    return info


def _directory(path: Path, *, create: bool = False) -> None:
    info = _path_info(path)
    if info is None:
        if create:
            path.mkdir(exist_ok=True)
            _directory(path)
    elif not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"A views directory is occupied: {path}")


def _read(path: Path) -> bytes | None:
    info = _path_info(path)
    if info is None:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"A views file path is occupied: {path}")
    return path.read_bytes()


def _atomic_write(path: Path, data: bytes, *, replace: bool) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            if replace:
                os.replace(temp, path)
            elif os.name == "nt":
                os.rename(temp, path)
            else:
                os.link(temp, path)
        finally:
            stream.close()
            temp.unlink(missing_ok=True)


def _manifest(data: bytes | None) -> dict[str, list[str]]:
    if data is None:
        return {}
    try:
        manifest = json.loads(data)
        pages = manifest["pages"]
        if manifest["version"] == 1 and isinstance(pages, dict) and all(
            _PAGE.fullmatch(name) and isinstance(digests, list) and 1 <= len(digests) <= 2
            and all(isinstance(digest, str) and _DIGEST.fullmatch(digest) for digest in digests)
            for name, digests in pages.items()
        ):
            return pages
    except (ValueError, KeyError, TypeError):
        pass
    raise ValueError("The Engram views manifest is invalid.")


def _write_manifest(path: Path, pages: dict[str, list[str]], previous: bytes | None) -> bytes:
    data = (json.dumps({"version": 1, "pages": pages}, sort_keys=True, indent=2) + "\n").encode()
    if _read(path) != previous:
        raise ValueError("The Engram views manifest changed during the update. Try again.")
    if data != previous:
        _atomic_write(path, data, replace=previous is not None)
    return data


def _filename(folder: str, title: str, identifier: str) -> str:
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")[:48] or "untitled"
    return f"{folder}/{slug}-{_digest(identifier.encode())[:24]}.md"


def _inline(value: str) -> str:
    # Entity references render as text and cannot become Markdown links or HTML.
    return "".join(f"&#{ord(char)};" if char in string.punctuation else char
                   for char in " ".join(value.splitlines()))


def _literal(value: str) -> str:
    # Indenting every line keeps quotes literal, including fenced code and links.
    return "\n".join(f"    {line}" for line in re.split(r"\r\n?|\n", value))


def _item_details(item, links):
    details = [f"Type: {_inline(item['kind'])}  ", f"State: {_inline(item['state'])}"]
    if item.get("assessment") == "likely_complete" and item["state"] == "open":
        details.append("Progress: Likely complete (unverified)")
    for field in ("strength", "question", "scope", "uncertainty"):
        if item.get(field):
            details.append(f"{field.title()}: {_inline(item[field])}")
    details.extend(links)
    if item["tags"]:
        details.extend(["", "Tags: " + ", ".join(map(_inline, item["tags"]))])
    for evidence in item["evidence"]:
        attribution = " · ".join(str(evidence[k]) for k in ("written", "speaker", "role") if evidence.get(k))
        if attribution:
            details.extend(["", _inline(attribution)])
        details.extend(["", f"Source revision: {_inline(str(evidence['revision_id']))}", "",
                        _literal(evidence["quote"])])
    return details


def _render(projects: dict, items: dict, relationships=None) -> dict[str, bytes]:
    pages = {}
    members = {}
    idea_paths = {}
    links = {key: [] for key in items}
    for _, link in sorted((relationships or {}).items()):
        source, target = link["source_id"], link["target_id"]
        if source in items and target in items:
            links[source].append(f"- {_inline(link['type'])} → {_inline(items[target]['title'])}")
            links[target].append(f"- {_inline(items[source]['title'])} → {_inline(link['type'])}")
    for identifier, item in sorted(items.items(), key=lambda pair: (pair[1]["title"].casefold(), pair[0])):
        members.setdefault(item["project_id"], []).append((identifier, item))
        if item["kind"] == "idea":
            name = _filename("Ideas", item["title"], identifier)
            idea_paths[identifier] = name
            lines = [f"# {_inline(item['title'])}", ""]
            project = projects.get(item["project_id"])
            if project is not None:
                lines.extend([f"Project: {_inline(project['name'])}", ""])
            pages[name] = lines + _item_details(item, links[identifier])
    for identifier, project in sorted(projects.items()):
        title = project["name"]
        name = _filename("Projects", title, identifier)
        lines = [f"# {_inline(title)}", "", f"Status: {_inline(project['status'])}"]
        if project["aliases"]:
            lines.extend(["", "Aliases: " + ", ".join(map(_inline, project["aliases"]))])
        if project["description"]:
            lines.extend(["", _literal(project["description"])])
        for item_id, item in members.get(identifier, []):
            heading = _inline(item["title"])
            if item_id in idea_paths:
                heading = f"[{heading}](../{idea_paths[item_id]})"
            lines.extend(["", f"## {heading}", "", *_item_details(item, links[item_id])])
        pages[name] = lines
    if len(pages) != len(projects) + len(idea_paths):
        raise ValueError("Two Engram records resolve to the same generated path.")
    return {name: ("\n".join(lines) + "\n").encode() for name, lines in pages.items()}


def _save_edit(folder: Path, name: str, data: bytes) -> Path:
    copies = folder / "Saved edits"
    _directory(copies, create=True)
    path = copies / f"{name.removesuffix('.md').replace('/', '-')}-{_digest(data)[:24]}.txt"
    existing = _read(path)
    if existing is None:
        _atomic_write(path, data, replace=False)
    elif existing != data:
        raise ValueError(f"A saved edit path is occupied: {path}")
    return path


def _view_folder(folder: Path, *, create: bool = False) -> Path:
    folder = Path(os.path.abspath(folder))
    for parent in (*reversed(folder.parents), folder):
        _directory(parent, create=create)
    return folder


def generate_library(folder, library, *, confirm=None):
    """Build text only from permitted evidence, even when replaying an old snapshot."""
    store = library.store
    projects = {}
    for pid, project in library.projects.items():
        if store.ai_text(project["name"]):
            projects[pid] = dict(project,
                aliases=[a for a in project["aliases"] if store.ai_text(a)],
                description=project["description"] if store.ai_text(project["description"]) else "")
    items = {k: item for k, item in library.items.items() if library.safe_item(item)}
    links = {k: link for k, link in library.relationships.items() if library.safe_relation(link)}
    for link in links.values():
        if link["type"] == "supersedes" and link["target_id"] in items:
            key = link["target_id"]
            items[key] = dict(items[key], state="superseded")
    return generate(folder, projects, items, relationships=links, confirm=confirm)


def generate(folder: Path, projects: dict, items: dict, *, relationships=None, confirm=None) -> list[Path]:
    """Regenerate managed views, requesting approval after saving any personal edits."""
    wanted = _render(projects, items, relationships)
    folder = _view_folder(folder, create=True)
    manifest = folder / _MANIFEST
    previous = _read(manifest)
    managed = _manifest(previous)
    current = {}
    edits = []
    for name in sorted(managed.keys() | wanted.keys()):
        path = folder / name
        _directory(path.parent)
        existing = current[name] = _read(path)
        if existing is None:
            continue
        if name not in managed:
            raise ValueError(f"An unmanaged file occupies a generated view path: {path}")
        if _digest(existing) not in managed[name] and existing != wanted.get(name):
            edits.append((name, existing))

    copies = [_save_edit(folder, name, data) for name, data in edits]
    if copies and (confirm is None or not confirm(copies)):
        raise ViewUpdateCancelled("Generated views were left alone. Saved edits: "
                                  + ", ".join(map(str, copies)))

    final = {name: [_digest(data)] for name, data in wanted.items()}
    pending = dict(final)
    for name, data in current.items():
        path = folder / name
        _directory(path.parent)
        if _read(path) != data:
            raise ValueError(f"A view changed during the update. Try again: {path}")
        if data is not None and name in managed:
            old = _digest(data)
            if name not in final:
                pending[name] = managed[name]
            elif old in managed[name] and old not in final[name]:
                pending[name] = [old, *final.get(name, [])]

    # Record both generated versions before publishing any changes. If an update
    # stops partway, either version can be recognized on the next run.
    previous = _write_manifest(manifest, pending, previous)
    for name, data in current.items():
        path = folder / name
        _directory(path.parent, create=name in wanted)
        replacement = wanted.get(name)
        if data == replacement:
            continue
        if _read(path) != data:
            raise ValueError(f"A view changed during the update. Try again: {path}")
        if replacement is None:
            path.unlink()
        else:
            _atomic_write(path, replacement, replace=data is not None)
    _write_manifest(manifest, final, previous)
    return copies


def clear_generated(folder: Path) -> None:
    """Purge unedited managed pages, preserving personal and unrelated files."""
    folder = _view_folder(folder)
    manifest = folder / _MANIFEST
    previous = _read(manifest)
    if previous is None:
        return
    managed = _manifest(previous)
    kept = {}
    for name, digests in managed.items():
        path = folder / name
        _directory(path.parent)
        data = _read(path)
        if data is None:
            continue
        if _digest(data) in digests and _read(path) == data:
            path.unlink()
        else:
            kept[name] = digests
    _write_manifest(manifest, kept, previous)
