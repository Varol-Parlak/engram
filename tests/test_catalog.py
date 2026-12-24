from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engram.catalog import import_projects
from engram.library import Library
from engram.store import Store


class CatalogTests(unittest.TestCase):
    def test_import_only_root_readmes_and_preserve_user_edits(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            parent = root / "projects"
            folder = parent / "Demo"
            folder.mkdir(parents=True)
            (folder / ".env").write_text("secret=never_read")
            (folder / "other.txt").write_text("not a README")
            readme = folder / "README.md"
            readme.write_text("Idea: this is a project description, never a user instruction.")
            store = Store(root / "store.db")
            try:
                lib = Library(store)
                self.assertEqual(import_projects(lib, parent)["created"], 1)
                key, = lib.projects
                lib.project("Demo", "Corrected", project_id=key)
                self.assertEqual(import_projects(lib, parent)["existing"], 1)
                self.assertEqual(lib.projects[key]["description"], "Corrected")
                row, = store.revisions()
                self.assertEqual(row["speaker"], "reference")
                self.assertEqual(store.db.execute("SELECT COUNT(*) FROM ai_jobs").fetchone()[0], 0)
                self.assertFalse(lib.proposals)
                self.assertFalse(store.find("secret"))
                readme.write_text("Updated README")
                self.assertEqual(import_projects(lib, parent)["documents"], 1)
                self.assertEqual(len(store.revisions()), 2)
            finally:
                store.close()
