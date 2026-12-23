import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram.views import ViewUpdateCancelled, clear_generated, generate


class ViewsTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "Views"
        self.projects = {
            "project": dict(id="project", name="Nimbos", aliases=["Voice assistant"],
                            description="A coding assistant", status="active"),
        }
        self.items = {
            "voice": dict(id="voice", title="Voice commands", kind="idea", state="suggested",
                          project_id="project", tags=["feature"], evidence=[
                              dict(revision_id="revision-one", quote="Nimbos’a sesli komut eklesem güzel olur."),
                          ]),
            "game": dict(id="game", title="Game subtitles", kind="idea", state="suggested",
                         project_id=None, tags=[], evidence=[
                             dict(revision_id="revision-two", quote="Oyunlar için altyazı."),
                         ]),
        }

    def generate(self, **kwargs):
        return generate(self.folder, self.projects, self.items, **kwargs)

    def project_page(self):
        page, = (self.folder / "Projects").glob("*.md")
        return page

    def test_views_link_to_accepted_ideas_and_preserve_literal_evidence(self):
        quote = "Nimbos’a öneri.\r![remote](https://example.invalid/x)\n```\n<script>x</script>"
        self.items["voice"]["evidence"][0]["quote"] = quote
        self.items["voice"]["title"] = "[voice](https://example.invalid/y)"
        self.assertEqual(self.generate(), [])
        voice, = (self.folder / "Ideas").glob("voice-https-*.md")
        game, = (self.folder / "Ideas").glob("game-subtitles-*.md")
        project = self.project_page().read_text(encoding="utf-8")
        for page in (voice.read_text(encoding="utf-8"), project):
            self.assertIn("Source revision: revision&#45;one", page)
            self.assertIn("    Nimbos’a öneri.\n    ![remote](https://example.invalid/x)", page)
            self.assertIn("    ```\n    <script>x</script>", page)
            self.assertNotIn("https://example.invalid/y", page)
        self.assertIn(f"](../Ideas/{voice.name})", project)
        self.assertIn("Voice assistant", project)
        self.assertNotIn(game.name, project)
        self.assertIn("Oyunlar için altyazı.", game.read_text(encoding="utf-8"))

    def test_collisions_and_rename_preserve_ids_and_unrelated_notes(self):
        self.projects["other"] = dict(self.projects["project"], id="other", name="Voïces")
        self.generate()
        old_pages = set((self.folder / "Projects").glob("*.md"))
        self.assertEqual(len(old_pages), 2)
        notes = self.folder / "Projects" / "Notes.md"
        notes.write_bytes(b"personal")
        self.projects["project"]["name"] = "Renamed"
        self.generate()
        renamed, = (self.folder / "Projects").glob("renamed-*.md")
        old, = old_pages - set((self.folder / "Projects").glob("*.md"))
        self.assertEqual(old.stem.rsplit("-", 1)[1], renamed.stem.rsplit("-", 1)[1])
        self.assertEqual(notes.read_bytes(), b"personal")

    def test_edited_obsolete_pages_are_saved_before_approval(self):
        self.generate()
        old = self.project_page()
        personal = b"A personal edit\r\n"
        old.write_bytes(personal)
        self.projects["project"]["name"] = "Renamed"
        with self.assertRaises(ViewUpdateCancelled):
            self.generate()
        self.assertEqual(old.read_bytes(), personal)
        self.assertFalse(list((self.folder / "Projects").glob("renamed-*.md")))

        def approve(copies):
            saved, = copies
            self.assertEqual(saved.read_bytes(), personal)
            self.assertEqual(old.read_bytes(), personal)
            return True

        saved, = self.generate(confirm=approve)
        self.assertEqual(saved.read_bytes(), personal)
        self.assertFalse(old.exists())
        self.assertIn("# Renamed", self.project_page().read_text(encoding="utf-8"))
        self.assertEqual(list(saved.parent.iterdir()), [saved])

    def test_edited_current_pages_are_kept_if_approval_is_refused(self):
        self.generate()
        page = self.project_page()
        page.write_bytes(b"Personal text")
        with self.assertRaises(ViewUpdateCancelled):
            self.generate(confirm=lambda copies: False)
        self.assertEqual(page.read_bytes(), b"Personal text")
        copy, = self.generate(confirm=lambda copies: True)
        self.assertEqual(copy.read_bytes(), b"Personal text")
        self.assertIn("# Nimbos", page.read_text(encoding="utf-8"))

    def test_clear_and_unmanaged_collisions_preserve_personal_files(self):
        self.generate()
        project = self.project_page()
        generated = project.read_bytes()
        project.write_bytes(b"edited")
        notes = self.folder / "Ideas" / "Notes.md"
        notes.write_bytes(b"personal")
        clear_generated(self.folder)
        self.assertEqual(project.read_bytes(), b"edited")
        self.assertEqual(list(notes.parent.glob("*.md")), [notes])
        manifest = self.folder / ".engram-views.json"
        manifest.unlink()
        project.write_bytes(generated)
        with self.assertRaisesRegex(ValueError, "unmanaged"):
            self.generate()
        self.assertEqual(project.read_bytes(), generated)
        self.assertEqual(notes.read_bytes(), b"personal")

    def test_refuses_symlinked_view_directories(self):
        self.folder.mkdir()
        target = self.root / "personal"
        target.mkdir()
        try:
            (self.folder / "Projects").symlink_to(target, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"Cannot create a directory symlink: {error}")
        with self.assertRaisesRegex(ValueError, "points elsewhere"):
            self.generate()
        self.assertEqual(list(target.iterdir()), [])

    def test_interrupted_updates_can_be_retried_without_losing_ownership(self):
        self.generate()
        self.projects["project"]["description"] = "A new description"
        self.items["game"]["state"] = "open"
        project = self.project_page()
        replace = os.replace

        def fail_project_replace(source, target):
            if target == project:
                raise OSError("View is open elsewhere")
            replace(source, target)

        with patch("engram.views.os.replace", side_effect=fail_project_replace):
            with self.assertRaisesRegex(OSError, "open elsewhere"):
                self.generate()
        game, = (self.folder / "Ideas").glob("game-subtitles-*.md")
        self.assertIn("State: open", game.read_text(encoding="utf-8"))
        self.assertIn("A coding assistant", project.read_text(encoding="utf-8"))
        self.assertEqual(self.generate(), [])
        self.assertIn("A new description", project.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
