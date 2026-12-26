"""Exercise the desktop lifecycle without opening a browser or registering hotkeys."""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from engram import __main__ as entry
from engram import web_desktop as desktop, windows


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.server = Mock(url="http://127.0.0.1:12345/?token=test")
        self.service = self.server.service
        self.service.hide_event = Event()
        self.service.search_requested = Event()
        self.service.tray_available = False
        self.shell = Mock()
        self.start = self.enterContext(patch.object(windows, "start_shell", return_value=self.shell))
        self.open = self.enterContext(patch.object(desktop.webbrowser, "open", return_value=True))
        self.launch = self.enterContext(patch.object(desktop.subprocess, "Popen"))
        self.process = self.launch.return_value
        self.process.pid = 99
        self.process.poll.return_value = None
        with patch.object(desktop, "find_app_browser", return_value=None):
            self.app = desktop._Desktop(self.home, self.server)
        self.app.browser = "browser.exe"
        self.native = self.app.native = Mock()
        self.native.find.return_value = 321

    def test_hidden_start_never_launches_browser_until_requested(self):
        self.service._shutdown_event.wait.side_effect = [False, True]
        self.app.run(tray=True)
        self.start.assert_called_once_with(self.home, self.app.show, self.service.request_shutdown)
        self.shell.poll.assert_called_once()
        self.shell.close.assert_called_once()
        self.launch.assert_not_called()
        self.open.assert_not_called()
        self.assertFalse((self.home / "ui-profile").exists())

    def test_open_from_tray_hide_restore_and_exit(self):
        self.service._shutdown_event.wait.side_effect = [False, False, False, True]
        steps = iter([self.app.show, self.service.hide_event.set, self.app.show])
        self.shell.poll.side_effect = lambda: next(steps)()
        self.app.run(tray=True)
        self.launch.assert_called_once()
        args = self.launch.call_args.args[0]
        self.assertIn(f"--app={self.server.url}#search", args)
        self.assertIn(f"--user-data-dir={self.home / 'ui-profile'}", args)
        self.native.find.assert_called_once_with({99})
        self.native.move.assert_called_once()
        self.native.show.assert_called_once_with(321, 0)
        self.native.restore.assert_called_once_with(321)
        self.assertTrue(self.service.search_requested.is_set())
        self.assertFalse(self.service.hide_event.is_set())
        self.native.post.assert_called_once_with(321, windows._WM_CLOSE, 0, 0)
        self.process.terminate.assert_not_called()
        self.shell.close.assert_called_once()

    def test_window_close_keeps_service_alive_and_allows_reopening(self):
        self.service._shutdown_event.wait.side_effect = [False, False, False, True]
        replacement = Mock(pid=100)
        replacement.poll.return_value = None
        self.launch.side_effect = [self.process, replacement]
        self.native.find.side_effect = [321, 654]
        self.native.matches.side_effect = lambda hwnd, pids: bool(pids)

        def close_window():
            self.assertTrue(self.service.tray_available)
            self.process.poll.return_value = 0

        steps = iter([lambda: None, close_window, self.app.show])
        self.shell.poll.side_effect = lambda: next(steps)()
        self.app.run(tray=False)
        self.assertEqual(self.launch.call_count, 2)
        self.assertIn(f"--app={self.server.url}", self.launch.call_args_list[0].args[0])
        self.assertIn(f"--app={self.server.url}#search", self.launch.call_args_list[1].args[0])
        self.native.post.assert_called_once_with(654, windows._WM_CLOSE, 0, 0)
        self.shell.close.assert_called_once()

    def test_tray_failure_forces_visible_start_and_exit_with_window(self):
        self.start.side_effect = OSError("tray unavailable")
        self.service._shutdown_event.wait.side_effect = [False]
        self.process.poll.return_value = 0
        with self.assertLogs(desktop.__name__, "WARNING"):
            self.app.run(tray=True)
        self.launch.assert_called_once()
        self.assertFalse(self.service.tray_available)
        self.native.post.assert_not_called()

    def test_no_dedicated_browser_opens_tab_without_controlling_other_windows(self):
        self.app.browser = None
        self.app.native = None
        self.service._shutdown_event.wait.side_effect = [False, True]
        self.app.run(tray=False)
        self.open.assert_called_once_with(self.server.url)
        self.launch.assert_not_called()
        self.assertFalse(self.service.tray_available)
        self.shell.close.assert_called_once()

    def test_launch_error_falls_back_to_default_browser(self):
        self.launch.side_effect = OSError("missing browser")
        self.service._shutdown_event.wait.return_value = True
        with self.assertLogs(desktop.__name__, "WARNING"):
            self.app.run(tray=False)
        self.open.assert_called_once_with(self.server.url)
        self.assertFalse(self.service.tray_available)

    def test_same_title_in_another_process_is_never_controlled(self):
        native = object.__new__(desktop._NativeWindow)
        native.owner = lambda hwnd, pid: setattr(pid._obj, "value", 99)
        native.title = lambda hwnd, out, size: setattr(out, "value", "Engram")
        native.name = lambda hwnd, out, size: setattr(out, "value", "Chrome_WidgetWin_1")
        self.assertTrue(native.matches(321, {99}))
        self.assertFalse(native.matches(321, {123}))
        native.title = lambda hwnd, out, size: setattr(out, "value", "Some other tab")
        self.assertFalse(native.matches(321, {99}))

    def test_duplicate_launch_activates_library_unless_starting_hidden(self):
        msvcrt = Mock()
        msvcrt.locking.side_effect = OSError("already running")
        with (
            patch.dict(os.environ, LOCALAPPDATA=str(self.home)),
            patch.dict(sys.modules, msvcrt=msvcrt),
            patch.object(entry.sys, "platform", "win32"),
            patch.object(windows, "show_running", return_value=True) as show,
            patch.object(desktop, "run") as launch,
        ):
            entry.main()
            entry.main(tray=True)
        show.assert_called_once_with(self.home / "Engram")
        launch.assert_not_called()

    def test_source_launch_passes_tray_request_to_modern_desktop(self):
        with (
            patch.dict(os.environ, LOCALAPPDATA=str(self.home)),
            patch.object(desktop, "run") as launch,
        ):
            entry.main(tray=True)
        launch.assert_called_once_with(self.home / "Engram", tray=True)
