import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram.export import export_library
from engram.library import Library
from engram.store import Store


class ExportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "app"
        self.store = Store(self.home / "engram.sqlite")
        self.addCleanup(self.store.close)
        self.library = Library(self.store)
        self.approved = self.root / "approved"
        self.approved.mkdir()
        self.store.set("roots", [str(self.approved)])
        self.parent = self.root / "exports"
        self.parent.mkdir()

    def test_exports_all_versions_state_evidence_and_history_as_data(self):
        origin = self.approved / "original.md"
        body = "First revision with İstanbul.\r\n<script>alert(1)</script>\r\n"
        first = self.store.capture(origin, body, root=self.approved, identity="file-identity",
                                   written="2026-04-07T06:05:04+00:00", uncertain=False)
        suggestion = "Oyunlar için altyazı eklesem güzel olur."
        second = self.store.capture(origin, suggestion, root=self.approved)
        self.store.db.execute("UPDATE sources SET path=?, deleted=1",
                              (str(self.approved / "moved.md"),))
        self.store.db.commit()
        self.library.queue_local(second, [dict(title="Add subtitles for games", kind="idea", state="suggested",
                                              project_id=None, quote=suggestion)])
        proposal, = self.library.proposals
        project = self.library.project("../<script>project</script>", description=body)
        item = self.library.manual("[idea](javascript:alert(1))", "idea", "open", project,
                                   revision_id=first, quote="<script>alert(1)</script>")
        self.library.project("Temporarily added")
        self.library.undo(self.library.history()[0]["seq"])
        before = self.store.db.total_changes
        output = export_library(self.library, self.parent)
        self.assertEqual(output.parent, self.parent)
        self.assertEqual(self.store.db.total_changes, before)

        def read_json(name):
            return json.loads((output / name).read_text(encoding="utf-8"))

        data = read_json("revisions.json")
        self.assertEqual(data["sources"][0]["path"], str(self.approved / "moved.md"))
        self.assertEqual(data["sources"][0]["deleted"], 1)
        revisions = data["revisions"]
        self.assertEqual([record["id"] for record in revisions], [first, second])
        self.assertEqual(revisions[0]["origin"], str(origin))
        self.assertEqual(revisions[0]["written"], "2026-04-07T06:05:04+00:00")
        self.assertEqual(revisions[0]["uncertain"], 0)
        self.assertEqual(
            [(output / revision["body_file"]).read_bytes() for revision in revisions],
            [body.encode("utf-8"), suggestion.encode("utf-8")],
        )
        state = read_json("library.json")
        self.assertEqual(state["projects"], self.library.projects)
        self.assertEqual(state["items"][item]["evidence"], self.library.items[item]["evidence"])
        self.assertEqual(state["pending_reviews"][proposal]["quote"], suggestion)
        self.assertEqual(state["pending_reviews"][proposal]["revision_id"], second)
        changes = read_json("changes.json")
        self.assertEqual(changes["events"], self.library.events)
        self.assertEqual(changes["disabled_event_sequences"], sorted(self.library.disabled))

        page, = (output / "Views" / "Ideas").glob("*.md")
        project_page, = (output / "Views" / "Projects").glob("*.md")
        idea_text = page.read_text(encoding="utf-8")
        self.assertIn("    <script>alert(1)</script>", idea_text)
        self.assertNotIn("](javascript:", idea_text)
        self.assertIn(f"](../Ideas/{page.name})", project_page.read_text(encoding="utf-8"))
        self.assertFalse(list(output.rglob("*.html")))

    def test_creates_distinct_directories_without_overwriting_existing_files(self):
        existing = self.parent / "README.txt"
        existing.write_bytes(b"personal")
        first = export_library(self.library, self.parent)
        second = export_library(self.library, self.parent)
        self.assertNotEqual(first, second)
        self.assertEqual(existing.read_bytes(), b"personal")
        self.assertTrue((first / "README.txt").is_file())
        self.assertTrue((second / "README.txt").is_file())

    def test_rejects_missing_folders_and_protected_path_overlap(self):
        nested = self.approved / "nested"
        nested.mkdir()
        existing_file = self.parent / "file"
        existing_file.touch()
        for path in (self.home, self.approved, nested, self.root,
                     self.parent / "missing", existing_file):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    export_library(self.library, path)
        self.assertEqual(list(nested.iterdir()), [])

    def test_rejects_aliases_to_or_from_protected_paths(self):
        alias = self.root / "alias"
        try:
            alias.symlink_to(self.approved, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"Cannot create a directory symlink: {error}")
        with self.assertRaises(ValueError):
            export_library(self.library, alias)
        self.store.set("roots", [str(alias)])
        with self.assertRaises(ValueError):
            export_library(self.library, self.approved)

    def test_write_failure_leaves_no_export(self):
        with patch("engram.export.views.generate", side_effect=OSError("Disk is full")):
            with self.assertRaisesRegex(OSError, "Disk is full"):
                export_library(self.library, self.parent)
        self.assertEqual(list(self.parent.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Windows publishes with a directory rename")
    def test_publication_does_not_replace_an_existing_directory(self):
        suffix = "a" * 32
        occupied = self.parent / f"Engram-export-{suffix}"
        occupied.mkdir()
        with patch("engram.export.uuid4") as mock_uuid:
            mock_uuid.return_value.hex = suffix
            with self.assertRaises(OSError):
                export_library(self.library, self.parent)
        self.assertEqual(list(self.parent.iterdir()), [occupied])
        self.assertEqual(list(occupied.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
