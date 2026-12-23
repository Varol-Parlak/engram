"""Read a bounded snapshot of the current branch of a local Git checkout."""

from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic


_SHA = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_REF = re.compile(rb"refs/[^\x00-\x20\x7f~^:?*\[\\]+")
_UNAVAILABLE = stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_OFFLINE | 0x00440000
_MAX_COMMITS = 100
_MAX_OUTPUT = 512_000
_MAX_METADATA = 8_000_000
_MAX_OBJECT_ENTRIES = 100_000
_TIMEOUT = 5


def _plain(info, file_type):
    return file_type(info.st_mode) and not getattr(info, "st_file_attributes", 0) & _UNAVAILABLE


def _read(path, limit):
    if not _plain(path.lstat(), stat.S_ISREG):
        raise ValueError("Unavailable Git metadata")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Oversized Git metadata")
    return data


def _head(metadata):
    head = _read(metadata / "HEAD", 4096).strip()
    if _SHA.fullmatch(head):
        return head
    ref = head.removeprefix(b"ref: ")
    if ref == head or not _REF.fullmatch(ref):
        return None
    parts = ref.decode("utf-8").split("/")
    if any(not part or part.startswith(".") or part.endswith(".") for part in parts):
        return None
    try:
        parent = metadata
        for part in parts[:-1]:
            parent = parent / part
            if not _plain(parent.lstat(), stat.S_ISDIR):
                raise ValueError("Unavailable ref directory")
        return _read(parent / parts[-1], 4096).strip()
    except FileNotFoundError:
        for line in _read(metadata / "packed-refs", _MAX_METADATA).split(b"\n"):
            sha, _, name = line.rstrip(b"\r").partition(b" ")
            if name == ref:
                return sha
    return None


def _local_objects(objects, deadline):
    """Reject redirected object stores and bound the metadata traversal."""
    if not _plain(objects.lstat(), stat.S_ISDIR):
        return False
    remaining = _MAX_OBJECT_ENTRIES
    pending = [objects]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                remaining -= 1
                if remaining < 0 or monotonic() >= deadline:
                    return False
                if entry.name.lower() in {"alternates", "http-alternates"}:
                    return False
                info = entry.stat(follow_symlinks=False)
                if _plain(info, stat.S_ISDIR):
                    pending.append(entry.path)
                elif not _plain(info, stat.S_ISREG):
                    return False
    return True


def _git_executable():
    # Look up an absolute executable without Windows' current-directory search.
    name = "git.exe" if os.name == "nt" else "git"
    for entry in os.get_exec_path():
        directory = Path(entry.strip('"'))
        if directory.is_absolute() and (git := shutil.which(str(directory / name))):
            return git
    return None


def _log(git, scratch, objects, count, deadline):
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "TEMP", "TMP") if key in os.environ}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="",
               GIT_NO_LAZY_FETCH="1", GIT_OBJECT_DIRECTORY=str(objects), LC_ALL="C")
    args = [git, "--no-pager", "--no-replace-objects", f"--git-dir={scratch}",
            "-c", "core.commitGraph=false", "log", "--no-notes", "--no-show-signature",
            "--no-decorate", "--no-patch", "--encoding=UTF-8", f"--max-count={count}", "-z",
            "--format=%H%x00%ct%x00%<(512,trunc)%s", "HEAD", "--"]
    with subprocess.Popen(args, cwd=scratch, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        output = []

        def read_output():
            try:
                output.append(process.stdout.read(_MAX_OUTPUT + 1))
            except OSError:
                pass

        reader = Thread(target=read_output, daemon=True)
        reader.start()
        reader.join(max(0, deadline - monotonic()))
        if not output or len(output[0]) > _MAX_OUTPUT:
            process.kill()
            reader.join()
            return b""
        try:
            return output[0] if process.wait(timeout=max(0, deadline - monotonic())) == 0 else b""
        except subprocess.TimeoutExpired:
            process.kill()
            return b""


def recent_commits(folder: Path, limit: int = _MAX_COMMITS) -> list[dict]:
    """Return up to 100 commits reachable from HEAD, ordered by committer time.

    A project needs its own real .git directory and local objects. Linked worktrees,
    submodules with gitfiles, missing Git, and unavailable metadata yield no history.
    Git runs against temporary metadata so it cannot load the checkout's config.
    """
    count = min(limit, _MAX_COMMITS)
    if count <= 0:
        return []
    deadline = monotonic() + _TIMEOUT
    try:
        folder = Path(folder).absolute()
        if ".." in folder.parts or any(not _plain(path.lstat(), stat.S_ISDIR)
                                       for path in (*reversed(folder.parents), folder, folder / ".git")):
            return []
        metadata = folder / ".git"
        if os.path.lexists(metadata / "commondir"):
            return []
        head = _head(metadata)
        if not head or not _SHA.fullmatch(head):
            return []
        objects = metadata / "objects"
        git = _git_executable()
        if not git or not _local_objects(objects, deadline) or monotonic() >= deadline:
            return []
        with TemporaryDirectory() as temporary:
            scratch = Path(temporary)
            (scratch / "refs").mkdir()
            (scratch / "HEAD").write_bytes(head + b"\n")
            if len(head) == 64:
                (scratch / "config").write_bytes(b"[core]\nrepositoryformatversion=1\n"
                                                 b"[extensions]\nobjectFormat=sha256\n")
            if os.path.lexists(metadata / "shallow"):
                (scratch / "shallow").write_bytes(_read(metadata / "shallow", _MAX_METADATA))
            result = _log(git, scratch, objects, count, deadline)
        if not result or not result.endswith(b"\0"):
            return []
        fields = result[:-1].split(b"\0")
        if len(fields) % 3 or len(fields) // 3 > count:
            return []
        commits = []
        for sha, stamp, text in zip(fields[::3], fields[1::3], fields[2::3]):
            if not _SHA.fullmatch(sha) or not stamp.isdigit():
                return []
            written = datetime.fromtimestamp(int(stamp), timezone.utc).isoformat()
            subject = " ".join(text.decode("utf-8", errors="replace").strip().splitlines())[:512]
            commits.append(dict(sha=sha.decode("ascii"), subject=subject, written=written))
        return sorted(commits, key=lambda commit: commit["written"], reverse=True)
    except (OSError, ValueError, OverflowError, subprocess.SubprocessError):
        return []
