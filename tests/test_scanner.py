from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import os
import stat
import unittest

from engram.scanner import Scanner


class ScannerTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.scanner = Scanner()

    def write(self, name, body):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return path

    def scan(self, *exclusions):
        return self.scanner.scan(self.root, list(exclusions))

    def test_stable_utf8_bom_and_rename_preserve_contents_and_identity(self):
        path = self.write("note.MD", b"partial")
        first = self.scan()
        self.assertEqual(first.files, [])
        self.assertEqual(first.present, {str(path)})
        self.assertEqual(first.pending, 1)
        original = "\ufeffİlk satır\r\nLast line".encode()
        path.write_bytes(original)
        self.assertEqual(self.scan().files, [])
        note, = self.scan().files
        self.assertEqual(note.body, "İlk satır\r\nLast line")
        self.assertTrue(note.written.endswith("+00:00"))

        moved = path.rename(self.root / "renamed.md")
        first_after_rename = self.scan()
        self.assertEqual(first_after_rename.files, [])
        self.assertEqual(first_after_rename.present, {str(moved)})
        renamed, = self.scan().files
        self.assertEqual(renamed.path, str(moved))
        self.assertEqual(renamed.identity, note.identity)
        self.assertEqual(renamed.body, note.body)
        self.assertEqual(moved.read_bytes(), original)

    def test_exclusions_temporary_files_and_conflict_copies(self):
        for name in (
            "private/secret.md", "outer/private/keep.md", "draft.txt",
            "outer/draft.txt", "outer/temporary.part.md", "outer/typing.md.tmp",
            "outer/~typing.md", "archive.dat",
        ):
            self.write(name, b"ignored unless explicitly included")
        conflict = self.write("outer/notes.sync-conflict-20261223.md", b"edited")
        permitted = self.root / "outer/private/keep.md"
        self.scan("private", "**/draft.txt")
        result = self.scan("private", "**/draft.txt")
        self.assertEqual({item.path for item in result.files}, {str(conflict), str(permitted)})
        self.assertEqual(result.present, {str(conflict), str(permitted)})

    def test_changed_file_at_end_of_read_waits_for_new_probes(self):
        path = self.write("note.txt", b"before")
        self.scan()
        original_lstat = Path.lstat
        observations = 0

        def lstat(current):
            nonlocal observations
            if current == path:
                observations += 1
                if observations == 2:
                    current.write_bytes(b"after the file was opened")
            return original_lstat(current)

        with patch.object(Path, "lstat", lstat):
            interrupted = self.scan()
        self.assertEqual(interrupted.files, [])
        self.assertEqual(interrupted.pending, 1)
        self.assertEqual(self.scan().files, [])
        note, = self.scan().files
        self.assertEqual(note.body, "after the file was opened")

    def test_bad_file_retries_are_bounded_until_metadata_changes(self):
        path = self.write("bad.md", b"\xff")
        with patch.object(self.scanner, "_read", wraps=self.scanner._read) as read:
            for _ in range(6):
                result = self.scan()
            self.assertEqual(read.call_count, 3)
        self.assertEqual(result.files, [])
        self.assertEqual(result.pending, 0)
        self.assertEqual(result.present, {str(path)})
        self.assertEqual(result.problems, ["'bad.md' is not valid UTF-8"])
        path.write_bytes(b"now readable")
        self.assertEqual(self.scan().files, [])
        note, = self.scan().files
        self.assertEqual(note.body, "now readable")

    def test_unavailable_folder_leaves_scan_incomplete(self):
        visible = self.write("visible.md", b"available")
        blocked = self.write("cloud/nested.md", b"unavailable").parent
        original_scandir = os.scandir

        def scandir(path):
            if path == blocked:
                raise PermissionError(str(path))
            return original_scandir(path)

        with patch("engram.scanner.os.scandir", side_effect=scandir):
            self.scan()
            result = self.scan()
        self.assertFalse(result.complete)
        self.assertEqual(result.problems, ["'cloud' could not be scanned"])
        self.assertEqual([file.path for file in result.files], [str(visible)])

    def test_offline_file_and_junction_skip_file_stat_and_read(self):
        offline = self.write("online.md", b"")
        self.write("linked/outside.md", b"outside")
        original_scandir = os.scandir
        original_lstat = Path.lstat

        @contextmanager
        def scandir(path):
            self.assertEqual(path, self.root)
            with original_scandir(path) as entries:
                wrapped = []
                for entry in entries:
                    metadata = (
                        SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_OFFLINE)
                        if entry.name == offline.name
                        else SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=stat.IO_REPARSE_TAG_MOUNT_POINT)
                    )
                    wrapped.append(SimpleNamespace(name=entry.name, stat=Mock(return_value=metadata)))
                yield wrapped

        def lstat(path):
            self.assertEqual(path, self.root)
            return original_lstat(path)

        with patch("engram.scanner.os.scandir", scandir), patch.object(Path, "lstat", lstat):
            self.scan()
            result = self.scan()
        self.assertTrue(result.complete)
        self.assertEqual(result.present, {str(offline)})
        self.assertEqual(result.pending, 1)
        self.assertEqual(result.files, [])
        self.assertEqual(result.problems, ["'online.md' is an online-only file"])
