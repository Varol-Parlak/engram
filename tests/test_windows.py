import ctypes
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

from engram import windows


class WindowsShellTests(unittest.TestCase):
    def test_callbacks_are_deferred_to_desktop_loop_and_cleanup_releases_native_handles(self):
        on_show = Mock()
        on_exit = Mock()
        user32, kernel32, shell32 = Mock(), Mock(), Mock()
        user32.CreateWindowExW.return_value = 123
        user32.LoadIconW.return_value = 456
        user32.RegisterWindowMessageW.return_value = 0xC000
        user32.TrackPopupMenu.return_value = windows._EXIT
        user32.PeekMessageW.side_effect = [True, False]
        kernel32.GetModuleHandleW.return_value = 789
        dlls = {"user32": user32, "kernel32": kernel32, "shell32": shell32}
        with (
            patch.object(windows.sys, "platform", "win32"),
            patch.object(ctypes, "WinDLL", side_effect=lambda name, **options: dlls[name], create=True),
            patch.object(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, create=True),
        ):
            shell = windows.start_shell(Path("synthetic"), on_show, on_exit)

        def dispatch(message, wparam=0, lparam=0):
            cls = user32.RegisterClassW.call_args.args[0]._obj
            cls.lpfnWndProc(123, message, wparam, lparam)

        dispatch(windows._WM_HOTKEY, windows._HOTKEY)
        dispatch(windows._WM_SHOW)
        dispatch(windows._WM_TRAY, lparam=windows._WM_LBUTTONUP)
        dispatch(windows._WM_TRAY, lparam=windows._WM_RBUTTONUP)
        dispatch(0xC000)
        self.assertEqual(shell32.Shell_NotifyIconW.call_count, 2)
        on_show.assert_not_called()
        on_exit.assert_not_called()
        shell.poll()
        user32.DispatchMessageW.assert_called_once()
        self.assertEqual(on_show.call_count, 3)
        on_exit.assert_called_once_with()
        shell.close()
        shell.close()
        self.assertEqual(shell32.Shell_NotifyIconW.call_args.args[0], windows._NIM_DELETE)
        user32.UnregisterHotKey.assert_called_once_with(123, windows._HOTKEY)
        user32.DestroyWindow.assert_called_once_with(123)
        user32.UnregisterClassW.assert_called_once()

    def test_second_launch_targets_only_the_running_library(self):
        user32 = Mock()
        user32.FindWindowW.side_effect = [123, None]
        home = Path("workspace")
        with patch.object(ctypes, "WinDLL", return_value=user32, create=True):
            self.assertTrue(windows.show_running(home))
            self.assertFalse(windows.show_running(home / "different"))
        first, second = user32.FindWindowW.call_args_list
        self.assertEqual(first.args, (windows._shell_name(home), None))
        self.assertNotEqual(first.args, second.args)
        user32.PostMessageW.assert_called_once_with(123, windows._WM_SHOW, 0, 0)

    def test_battery_distinguishes_dc_power_from_desktop_or_unknown_ac(self):
        kernel = Mock()

        def read(status):
            status._obj.ACLineStatus = ac_line
            status._obj.BatteryFlag = battery_flag
            status._obj.BatteryLifePercent = percent
            return 1

        kernel.GetSystemPowerStatus.side_effect = read
        with (
            patch.object(windows.sys, "platform", "win32"),
            patch.object(ctypes, "windll", Mock(kernel32=kernel), create=True),
        ):
            percent = 20
            for ac_line, battery_flag, expected in [(0, 1, True), (0, 128, False), (1, 1, False),
                                                     (255, 255, False)]:
                with self.subTest(ac_line=ac_line, battery_flag=battery_flag):
                    self.assertEqual(windows.on_battery(), expected)
                    self.assertFalse(windows.on_battery(below=20))
            ac_line, battery_flag, percent = 0, 1, 19
            self.assertTrue(windows.on_battery(below=20))

    def test_cpu_uses_counter_deltas_and_memory_can_pause_on_the_first_call(self):
        kernel = Mock()

        def memory(status):
            status._obj.dwMemoryLoad = memory_load
            return 1

        kernel.GlobalMemoryStatusEx.side_effect = memory
        memory_load = 92
        with (
            patch.object(windows.sys, "platform", "win32"),
            patch.object(ctypes, "windll", Mock(kernel32=kernel), create=True),
            patch.object(windows, "_last_cpu_sample", None),
            patch.object(windows, "_last_cpu_load", False),
            patch.object(windows.time, "monotonic", side_effect=[1, 1, 2, 3, 4]),
            patch.object(windows, "_cpu_times", side_effect=[(1, 1, 1), (1, 1, 1), (6, 51, 51),
                                                            (51, 101, 51), (51, 101, 51)]),
        ):
            self.assertTrue(windows.heavy_load())
            self.assertFalse(windows.heavy_load(memory_limit=95))
            memory_load = 50
            self.assertTrue(windows.heavy_load())
            self.assertFalse(windows.heavy_load())
            self.assertFalse(windows.heavy_load())


class WindowsStartupTests(unittest.TestCase):
    def test_opt_in_updates_only_engram_under_current_user(self):
        registry = MagicMock()
        with (
            patch.object(windows.sys, "platform", "win32"),
            patch.dict(sys.modules, {"winreg": registry}),
            patch.object(windows, "_startup_command", return_value='"C:\\Engram" --tray'),
        ):
            windows.set_startup(True)
            windows.set_startup(False)
            registry.OpenKey.side_effect = FileNotFoundError
            windows.set_startup(False)

        registry.CreateKeyEx.assert_called_once_with(registry.HKEY_CURRENT_USER, windows._RUN_KEY, 0,
                                                     registry.KEY_SET_VALUE)
        registry.SetValueEx.assert_called_once_with(registry.CreateKeyEx.return_value.__enter__.return_value,
                                                    "Engram", 0, registry.REG_SZ, '"C:\\Engram" --tray')
        registry.DeleteValue.assert_called_once_with(registry.OpenKey.return_value.__enter__.return_value,
                                                     "Engram")

    def test_source_startup_includes_the_module_and_checkout_directory(self):
        with patch.object(windows.Path, "is_file", return_value=True):
            command = windows._startup_command()
        self.assertIn("pythonw.exe", command)
        self.assertIn("'-m','engram','--tray'", command)
        self.assertIn(windows.Path(windows.__file__).resolve().parent.parent.as_posix(), command)

    def test_frozen_startup_passes_tray_to_the_executable(self):
        with patch.object(windows.sys, "frozen", True, create=True):
            self.assertEqual(windows._startup_command(),
                             windows.subprocess.list2cmdline([sys.executable, "--tray"]))
