"""Poll a synced inbox for stable local Markdown and text files."""

from dataclasses import dataclass
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from pathlib import Path
import os
import stat


_EXTENSIONS = {".md", ".markdown", ".txt"}
_MAX_FAILURES = 3
_RECALL_ON_OPEN = 0x00040000
_RECALL_ON_DATA_ACCESS = 0x00400000
_OFFLINE = stat.FILE_ATTRIBUTE_OFFLINE | _RECALL_ON_OPEN | _RECALL_ON_DATA_ACCESS
_NAME_SURROGATE = 0x20000000  # Windows reparse tags for links and mount points.


@dataclass(frozen=True)
class InboxFile:
    path: str
    body: str
    written: str
    identity: str


@dataclass
class Scan:
    files: list[InboxFile]
    present: set[str]
    complete: bool
    problems: list[str]
    pending: int


@dataclass
class _Probe:
    signature: tuple[int, ...]
    failures: int = 0
    problem: str = ""


def _attributes(info: os.stat_result) -> int:
    return getattr(info, "st_file_attributes", 0)


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_reparse_tag", 0) & _NAME_SURROGATE
    )


def _signature(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev, info.st_ino, info.st_mode, info.st_size,
        info.st_mtime_ns, _attributes(info),
    )


def _version(info: os.stat_result) -> tuple[int, ...]:
    return (*_signature(info), info.st_ctime_ns)


def _matches(parts: tuple[str, ...], pattern: tuple[str, ...]) -> bool:
    if not pattern:
        return not parts
    head, *tail = pattern
    if head == "**":
        return any(_matches(parts[index:], tuple(tail)) for index in range(len(parts) + 1))
    return bool(parts) and fnmatchcase(parts[0], head) and _matches(parts[1:], tuple(tail))


def _exclusion_patterns(exclusions: list[str]) -> list[tuple[str, ...]]:
    return [
        tuple(part for part in os.path.normcase(pattern).replace("\\", "/").split("/")
              if part and part != ".")
        for pattern in exclusions
    ]


def _is_note(path: Path) -> bool:
    name = path.name.casefold()
    return (
        path.suffix.casefold() in _EXTENSIONS
        and not name.startswith((".", "~"))
        and Path(path.stem).suffix.casefold() not in {".part", ".partial", ".tmp", ".swp"}
    )


class Scanner:
    """Compare two successive probes before reading from a single polling thread."""

    def __init__(self) -> None:
        self._previous: dict[str, _Probe] = {}

    def scan(self, root: Path, exclusions: list[str]) -> Scan:
        root = Path(os.path.abspath(root))
        result = Scan([], set(), True, [], 0)
        probes: dict[str, _Probe] = {}
        patterns = _exclusion_patterns(exclusions)
        directories = [root]
        while directories:
            directory = directories.pop()
            name = directory.relative_to(root).as_posix()
            try:
                info = directory.lstat()
                if _is_link(info) or not stat.S_ISDIR(info.st_mode):
                    raise OSError
                if _attributes(info) & _OFFLINE:
                    result.complete = False
                    result.problems.append(f"{name!r} is an online-only folder")
                    continue
                with os.scandir(directory) as entries:
                    for entry in entries:
                        path = directory / entry.name
                        relative = tuple(map(os.path.normcase, path.relative_to(root).parts))
                        if any(_matches(relative, pattern) for pattern in patterns):
                            continue
                        self._visit(entry, path, directories, result, probes, root)
            except OSError:
                result.complete = False
                result.problems.append(f"{name!r} could not be scanned")
        self._previous = probes
        result.files.sort(key=lambda file: file.path)
        result.problems.sort()
        return result

    def _visit(
        self, entry: os.DirEntry[str], path: Path, directories: list[Path], result: Scan,
        probes: dict[str, _Probe], root: Path,
    ) -> None:
        key = str(path)
        name = path.relative_to(root).as_posix()
        candidate = _is_note(path)
        try:
            # Windows directory entries expose the offline flags without opening files.
            info = entry.stat(follow_symlinks=False)
        except OSError:
            # An unreadable entry could be a directory with already indexed descendants.
            result.complete = False
            result.problems.append(f"{name!r} could not be inspected")
            if candidate:
                result.present.add(key)
                result.pending += 1
            return
        if _is_link(info):
            return
        if stat.S_ISDIR(info.st_mode):
            if _attributes(info) & _OFFLINE:
                result.complete = False
                result.problems.append(f"{name!r} is an online-only folder")
            else:
                directories.append(path)
            return
        attrs = _attributes(info)
        if not stat.S_ISREG(info.st_mode) or not candidate:
            return
        result.present.add(key)
        if not attrs & _OFFLINE:
            try:
                info = path.lstat()  # DirEntry.stat omits inode and device on Windows.
            except OSError:
                result.problems.append(f"{name!r} could not be inspected")
                result.pending += 1
                return
            if _is_link(info) or not stat.S_ISREG(info.st_mode):
                result.pending += 1
                return
            attrs = _attributes(info)
        if attrs & _OFFLINE:
            result.problems.append(f"{name!r} is an online-only file")
            result.pending += 1
            return
        if attrs & stat.FILE_ATTRIBUTE_TEMPORARY:
            result.pending += 1
            return

        signature = _version(info)
        previous = self._previous.get(key)
        probe = previous if previous is not None and previous.signature == signature else _Probe(signature)
        probes[key] = probe
        if probe is not previous:
            result.pending += 1
            return
        if probe.failures < _MAX_FAILURES:
            try:
                file = self._read(path, info)
            except UnicodeDecodeError:
                probe.problem = "is not valid UTF-8"
            except OSError:
                probe.problem = "could not be read"
            else:
                if file is None:
                    # A change during the read resets the two-probe check.
                    del probes[key]
                    result.pending += 1
                else:
                    probe.failures = 0
                    result.files.append(file)
                return
            probe.failures += 1
        result.problems.append(f"{name!r} {probe.problem}")
        if probe.failures < _MAX_FAILURES:
            result.pending += 1

    @staticmethod
    def _read(path: Path, info: os.stat_result) -> InboxFile | None:
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as handle:
            opened = os.fstat(handle.fileno())
            # On Windows lstat and fstat can expose different ctime values after
            # a rename. Compare ctime between observations from the same API.
            if _signature(opened) != _signature(info):
                return None
            body = handle.read()
            if _version(os.fstat(handle.fileno())) != _version(opened):
                return None
        if _version(path.lstat()) != _version(info):
            return None
        written = datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()
        identity = f"{info.st_dev}:{info.st_ino}" if info.st_ino else str(path)
        return InboxFile(str(path), body.decode("utf-8-sig"), written, identity)
