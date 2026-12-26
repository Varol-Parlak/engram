from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engram import setup


class InstallerTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.home = Path(folder)
        self.source = self.home / "EngramSetup.exe"
        self.target = self.home / "Programs" / "Engram" / "Engram.exe"
        self.link = self.home / "Start Menu" / "Programs" / "Engram.lnk"
        self.source.write_bytes(b"synthetic installer")

    def test_install_copies_executable_and_points_shortcut_at_final_path(self):
        def write_link(link, target):
            link.write_text(str(target), encoding="utf-8")

        with patch.object(setup, "_write_shortcut", side_effect=write_link):
            setup._install(self.source, self.target, self.link)

        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())
        self.assertEqual(self.link.read_text(encoding="utf-8"), str(self.target))
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])
        self.assertEqual(list(self.link.parent.iterdir()), [self.link])

    def test_shortcut_creation_failure_preserves_existing_install(self):
        self.target.parent.mkdir(parents=True)
        self.link.parent.mkdir(parents=True)
        self.target.write_bytes(b"old installer")
        self.link.write_bytes(b"old shortcut")

        with patch.object(setup, "_write_shortcut", side_effect=OSError):
            with self.assertRaises(OSError):
                setup._install(self.source, self.target, self.link)

        self.assertEqual(self.target.read_bytes(), b"old installer")
        self.assertEqual(self.link.read_bytes(), b"old shortcut")
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])
        self.assertEqual(list(self.link.parent.iterdir()), [self.link])

    def test_install_replaces_old_desktop_launcher_with_installed_target(self):
        desktop = self.home / "Desktop" / "Engram.lnk"
        desktop.parent.mkdir()
        desktop.write_text("pythonw.exe -m engram")
        with (patch.object(setup, "_install_path", return_value=self.target),
              patch.object(setup, "_shortcut_path", side_effect={2: self.link, 16: desktop}.__getitem__),
              patch.object(setup, "_write_shortcut", side_effect=lambda link, target: link.write_text(str(target)))):
            setup._install_for_user(self.source)
        self.assertEqual(desktop.read_text(), str(self.target))
        self.assertEqual(self.link.read_text(), str(self.target))
        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())

    def test_cancel_setup_leaves_existing_files_alone(self):
        with (
            patch.object(setup.tk, "Tk") as root,
            patch.object(setup.messagebox, "askokcancel", return_value=False),
            patch.object(setup, "_install") as install,
        ):
            self.assertEqual(setup._show_installer(self.source, self.target), 0)
            install.assert_not_called()
            root.return_value.destroy.assert_called_once()
        self.assertFalse(self.target.exists())

    def test_frozen_setup_portable_and_installed_modes(self):
        with (
            patch.object(sys, "frozen", True, create=True),
            patch.object(setup, "_install_path", return_value=self.target),
            patch.object(setup, "_show_installer", return_value=0) as show,
            patch.object(setup, "run_app") as launch,
        ):
            with patch.object(sys, "executable", str(self.source)):
                with patch.object(sys, "argv", [str(self.source)]):
                    self.assertEqual(setup.main(), 0)
                show.assert_called_once_with(self.source.resolve(), self.target)
                launch.assert_not_called()
                with patch.object(sys, "argv", [str(self.source), "--portable"]):
                    self.assertEqual(setup.main(), 0)
                launch.assert_called_once_with(tray=False)
                with patch.object(sys, "argv", [str(self.source), "--tray"]):
                    self.assertEqual(setup.main(), 0)
                launch.assert_called_with(tray=True)
            with (
                patch.object(sys, "executable", str(self.target)),
                patch.object(sys, "argv", [str(self.target)]),
            ):
                self.assertEqual(setup.main(), 0)
            self.assertEqual(launch.call_count, 3)
            launch.assert_called_with(tray=False)
            show.assert_called_once()

    def test_smoke_test_rejects_nonempty_directory(self):
        with self.assertRaises(ValueError):
            setup._smoke_test(self.home)
        self.assertEqual(list(self.home.iterdir()), [self.source])

    def test_smoke_test_runs_headlessly_through_authenticated_api(self):
        home = self.home / "smoke"
        home.mkdir()
        with patch.object(setup.tk, "Tk") as root:
            setup._smoke_test(home)
            root.assert_not_called()
        self.assertTrue((home / "smoke-test.ok").is_file())
        self.assertTrue((home / "library" / "engram.sqlite").is_file())
