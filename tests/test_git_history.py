import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram.git_history import recent_commits


@unittest.skipUnless(shutil.which("git"), "Git is required for repository fixtures")
class GitHistoryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project with spaces & punctuation"
        self.project.mkdir()
        self.git("init", "--quiet")

    def git(self, *args, **extra_env):
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, **extra_env)
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=self.project, env=env, stderr=subprocess.PIPE, timeout=15,
        ).strip().decode("ascii")

    def commit(self, message, date="2026-01-03T06:00:00+03:00"):
        self.git("commit", "--quiet", "--allow-empty", "-m", message,
                 GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        return self.git("rev-parse", "HEAD")

    def test_heads_dates_subjects_and_limit(self):
        old = self.commit("First note", "2026-01-02T06:00:00+03:00")
        new = self.commit("Ağaç  update\ncontinued\n\nBody stays out of history")
        history = recent_commits(self.project)
        self.assertEqual(history, [
            dict(sha=new, subject="Ağaç  update continued", written="2026-01-03T03:00:00+00:00"),
            dict(sha=old, subject="First note", written="2026-01-02T03:00:00+00:00"),
        ])
        self.assertEqual(recent_commits(self.project, 1), history[:1])
        self.assertEqual(recent_commits(self.project, 0), [])

    def test_detached_head_uses_only_its_ancestors(self):
        first = self.commit("First commit")
        self.commit("Branch commit")
        self.git("checkout", "--quiet", "--detach", first)
        self.assertEqual([commit["sha"] for commit in recent_commits(self.project)], [first])

    def test_packed_history_ignores_checkout_and_environment_config(self):
        sha = self.commit("Packed commit")
        self.git("gc", "--quiet")
        config = self.project / ".git" / "config"
        config.write_text("[broken without closing bracket\n", encoding="utf-8")
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(config), "GIT_DIR": str(self.root)}):
            self.assertEqual([commit["sha"] for commit in recent_commits(self.project)], [sha])

    def test_unborn_missing_and_nested_non_repositories(self):
        self.assertEqual(recent_commits(self.project), [])
        self.commit("Parent history")
        child = self.project / "child"
        child.mkdir()
        self.assertEqual(recent_commits(child), [])
        self.assertEqual(recent_commits(self.root / "absent"), [])

    def test_external_gitfile_and_object_alternates_are_skipped(self):
        self.commit("Local history")
        external = self.root / "external"
        external.mkdir()
        (external / ".git").write_text(f"gitdir: {self.project / '.git'}\n", encoding="utf-8")
        self.assertEqual(recent_commits(external), [])
        (self.project / ".git" / "objects" / "info" / "alternates").write_text(
            str(self.root / "external-objects"), encoding="utf-8",
        )
        self.assertEqual(recent_commits(self.project), [])

    def test_linked_project_is_skipped(self):
        self.commit("Local history")
        link = self.root / "linked"
        try:
            link.symlink_to(self.project, target_is_directory=True)
        except OSError as error:
            self.skipTest(str(error))
        self.assertEqual(recent_commits(link), [])

    def test_missing_binary_and_expired_deadline_yield_empty_history(self):
        self.commit("Local history")
        with patch("engram.git_history._git_executable", return_value=None):
            self.assertEqual(recent_commits(self.project), [])
        with patch("engram.git_history._TIMEOUT", 0):
            self.assertEqual(recent_commits(self.project), [])


if __name__ == "__main__":
    unittest.main()
