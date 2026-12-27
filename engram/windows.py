"""Windows notification area, shortcut, startup, and system status."""

from collections import deque
import ctypes
from ctypes import wintypes
import hashlib
import logging
from pathlib import Path
import subprocess
import sys
from threading import Lock
import time


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_WM_HOTKEY = 0x0312
_WM_TRAY = 0x8001
_WM_SHOW = 0x8002
_WM_CLOSE = 0x0010
_WM_ENDSESSION = 0x0016
_WM_LBUTTONUP = 0x0202
_WM_RBUTTONUP = 0x0205
_SHOW = 1
_EXIT = 2
_HOTKEY = 1
_CTRL_ALT_NOREPEAT = 0x0002 | 0x0001 | 0x4000
_VK_SPACE = 0x20
_NIM_ADD = 0
_NIM_DELETE = 2
_NIF_MESSAGE_ICON_TIP = 0x0001 | 0x0002 | 0x0004
_CPU_LIMIT = 85
_MEMORY_LIMIT = 90


class _PowerStatus(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


class _MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class _NotifyIconData(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", wintypes.DWORD * 4),
        ("hBalloonIcon", wintypes.HICON),
    ]


def _bind(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


def _shell_name(home: Path) -> str:
    # Stable across launches, distinct for each library, without publishing its path.
    key = str(home.resolve()).casefold().encode("utf-8")
    return "EngramShell_" + hashlib.sha256(key).hexdigest()[:24]


def show_running(home: Path) -> bool:
    """Ask the shell holding this library's session lock to show itself."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    find = _bind(user32, "FindWindowW", wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
    post = _bind(user32, "PostMessageW", wintypes.BOOL, wintypes.HWND, wintypes.UINT,
                 wintypes.WPARAM, wintypes.LPARAM)
    hwnd = find(_shell_name(home), None)
    return bool(hwnd and post(hwnd, _WM_SHOW, 0, 0))


class _WindowsShell:
    def __init__(self, home, on_show, on_exit):
        self.callbacks = {_SHOW: on_show, _EXIT: on_exit}
        self.events = deque()
        self.closed = False
        self.hwnd = None
        self.hotkey = False
        self.icon = None
        self.class_name = _shell_name(home)
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        self.notify = _bind(shell32, "Shell_NotifyIconW", wintypes.BOOL,
                            wintypes.DWORD, ctypes.POINTER(_NotifyIconData))
        self._bind_window_functions()
        module = _bind(kernel32, "GetModuleHandleW", wintypes.HMODULE, wintypes.LPCWSTR)
        self.instance = module(None)

        wndproc_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

        class WindowClass(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", wndproc_type),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        self.window_proc = wndproc_type(self._window_proc)
        window_class = WindowClass(lpfnWndProc=self.window_proc, hInstance=self.instance,
                                   lpszClassName=self.class_name)
        register = _bind(self.user32, "RegisterClassW", wintypes.ATOM, ctypes.POINTER(WindowClass))
        self.taskbar_created = self.user32.RegisterWindowMessageW("TaskbarCreated")
        if not register(ctypes.byref(window_class)):
            raise ctypes.WinError(ctypes.get_last_error())

        try:
            self.hwnd = self.user32.CreateWindowExW(
                0, self.class_name, "Engram", 0, 0, 0, 0, 0, None, None, self.instance, None
            )
            if not self.hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            self._add_icon()
            self.hotkey = bool(self.user32.RegisterHotKey(self.hwnd, _HOTKEY, _CTRL_ALT_NOREPEAT, _VK_SPACE))
            if not self.hotkey:
                logging.getLogger(__name__).warning("Could not register Ctrl+Alt+Space for Engram")
        except BaseException:
            self.close()
            raise

    def _bind_window_functions(self):
        user32 = self.user32
        hwnd = wintypes.HWND
        boolean, unsigned, wide = wintypes.BOOL, wintypes.UINT, wintypes.LPCWSTR
        integer = ctypes.c_int
        _bind(user32, "CreateWindowExW", hwnd, wintypes.DWORD, wide, wide, wintypes.DWORD,
              integer, integer, integer, integer, hwnd, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p)
        _bind(user32, "DefWindowProcW", ctypes.c_ssize_t, hwnd, unsigned, wintypes.WPARAM, wintypes.LPARAM)
        _bind(user32, "DestroyWindow", boolean, hwnd)
        _bind(user32, "UnregisterClassW", boolean, wide, wintypes.HINSTANCE)
        _bind(user32, "RegisterWindowMessageW", unsigned, wide)
        _bind(user32, "LoadIconW", wintypes.HICON, wintypes.HINSTANCE, ctypes.c_void_p)
        _bind(user32, "RegisterHotKey", boolean, hwnd, integer, unsigned, unsigned)
        _bind(user32, "UnregisterHotKey", boolean, hwnd, integer)
        _bind(user32, "CreatePopupMenu", wintypes.HMENU)
        _bind(user32, "AppendMenuW", boolean, wintypes.HMENU, unsigned, ctypes.c_size_t, wide)
        _bind(user32, "DestroyMenu", boolean, wintypes.HMENU)
        _bind(user32, "GetCursorPos", boolean, ctypes.POINTER(wintypes.POINT))
        _bind(user32, "SetForegroundWindow", boolean, hwnd)
        _bind(user32, "TrackPopupMenu", unsigned, wintypes.HMENU, unsigned, integer, integer,
              integer, hwnd, ctypes.POINTER(wintypes.RECT))
        _bind(user32, "PostMessageW", boolean, hwnd, unsigned, wintypes.WPARAM, wintypes.LPARAM)
        msg = ctypes.POINTER(wintypes.MSG)
        _bind(user32, "PeekMessageW", boolean, msg, hwnd, unsigned, unsigned, unsigned)
        _bind(user32, "TranslateMessage", boolean, msg)
        _bind(user32, "DispatchMessageW", ctypes.c_ssize_t, msg)

    def _add_icon(self):
        icon = _NotifyIconData(cbSize=ctypes.sizeof(_NotifyIconData), hWnd=self.hwnd,
                               uID=1, uFlags=_NIF_MESSAGE_ICON_TIP, uCallbackMessage=_WM_TRAY,
                               hIcon=self.user32.LoadIconW(None, 32512), szTip="Engram")
        if not self.notify(_NIM_ADD, ctypes.byref(icon)):
            raise OSError("Windows could not create the Engram notification area icon")
        self.icon = icon

    def _window_proc(self, hwnd, message, wparam, lparam):
        if self.closed:
            return self.user32.DefWindowProcW(hwnd, message, wparam, lparam)
        if message == _WM_SHOW or (message == _WM_HOTKEY and wparam == _HOTKEY):
            self.events.append(_SHOW)
            return 0
        if message == _WM_CLOSE or (message == _WM_ENDSESSION and wparam):
            self.events.append(_EXIT)
            return 0
        if message == _WM_TRAY:
            if lparam == _WM_LBUTTONUP:
                self.events.append(_SHOW)
            elif lparam == _WM_RBUTTONUP:
                self._context_menu(hwnd)
            return 0
        if self.taskbar_created and message == self.taskbar_created and self.hwnd:
            try:
                self._add_icon()
            except OSError as error:
                logging.getLogger(__name__).warning("%s", error)
            return 0
        return self.user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _context_menu(self, hwnd):
        user32 = self.user32
        cursor = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(cursor)):
            return
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            if not (user32.AppendMenuW(menu, 0, _SHOW, "Show Engram")
                    and user32.AppendMenuW(menu, 0, _EXIT, "Exit")):
                return
            user32.SetForegroundWindow(hwnd)
            # Return the chosen command without sending WM_COMMAND.
            flags = 0x0002 | 0x0080 | 0x0100
            selected = user32.TrackPopupMenu(menu, flags, cursor.x, cursor.y, 0, hwnd, None)
            user32.PostMessageW(hwnd, 0, 0, 0)
            if selected in self.callbacks:
                self.events.append(selected)
        finally:
            user32.DestroyMenu(menu)

    def poll(self):
        """Dispatch native messages, then run callbacks outside the Win32 window procedure."""
        msg = wintypes.MSG()
        while not self.closed and self.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            self.user32.TranslateMessage(ctypes.byref(msg))
            self.user32.DispatchMessageW(ctypes.byref(msg))
        while self.events and not self.closed:
            self.callbacks[self.events.popleft()]()

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.icon is not None:
            self.notify(_NIM_DELETE, ctypes.byref(self.icon))
        if self.hotkey:
            self.user32.UnregisterHotKey(self.hwnd, _HOTKEY)
        if self.hwnd:
            self.user32.DestroyWindow(self.hwnd)
        self.user32.UnregisterClassW(self.class_name, self.instance)


def start_shell(home, on_show, on_exit):
    """Create the tray and shortcut on the thread that will poll and close them."""
    if sys.platform != "win32":
        return None
    return _WindowsShell(home, on_show, on_exit)


def on_battery(*, below: int | None = None) -> bool:
    if sys.platform != "win32":
        return False
    status = _PowerStatus()
    read = _bind(ctypes.windll.kernel32, "GetSystemPowerStatus", wintypes.BOOL,
                 ctypes.POINTER(_PowerStatus))
    return bool(read(ctypes.byref(status)) and status.ACLineStatus == 0
                and (status.BatteryFlag == 255 or not status.BatteryFlag & 128)
                and (below is None or status.BatteryLifePercent < below))


def _cpu_times(kernel):
    idle, system, user = (wintypes.FILETIME() for _ in range(3))
    pointer = ctypes.POINTER(wintypes.FILETIME)
    read = _bind(kernel, "GetSystemTimes", wintypes.BOOL, pointer, pointer, pointer)
    if not read(ctypes.byref(idle), ctypes.byref(system), ctypes.byref(user)):
        return None
    return tuple((value.dwHighDateTime << 32) | value.dwLowDateTime for value in (idle, system, user))


_cpu_lock = Lock()
_last_cpu_sample = None
_last_cpu_load = False


def _cpu_busy(times, now) -> bool:
    global _last_cpu_sample, _last_cpu_load
    if times is None:
        return False
    with _cpu_lock:
        if _last_cpu_sample is None:
            _last_cpu_sample = now, times
        previous_time, previous_times = _last_cpu_sample
        if now - previous_time >= 1:
            idle, system, user = (current - previous for current, previous in zip(times, previous_times))
            total = system + user
            _last_cpu_load = total > 0 and 0 <= idle <= total and (total - idle) * 100 >= total * _CPU_LIMIT
            _last_cpu_sample = now, times
        return _last_cpu_load


def heavy_load(*, memory_limit: int = _MEMORY_LIMIT) -> bool:
    """Check current physical memory and CPU pressure without blocking."""
    if sys.platform != "win32":
        return False
    kernel = ctypes.windll.kernel32
    memory = _MemoryStatus(dwLength=ctypes.sizeof(_MemoryStatus))
    read = _bind(kernel, "GlobalMemoryStatusEx", wintypes.BOOL, ctypes.POINTER(_MemoryStatus))
    memory_busy = read(ctypes.byref(memory)) and memory.dwMemoryLoad >= memory_limit
    cpu_busy = _cpu_busy(_cpu_times(kernel), time.monotonic())
    return bool(memory_busy or cpu_busy)


def _startup_command() -> str:
    executable = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return subprocess.list2cmdline([str(executable), "--tray"])
    pythonw = executable.with_name("pythonw.exe")
    if not pythonw.is_file():
        raise FileNotFoundError(f"Windows GUI Python launcher was not found at {pythonw}")
    # Run keys cannot set the process working directory, which a source checkout needs.
    directory = Path(__file__).resolve().parent.parent.as_posix()
    launch = f"import sys,subprocess;subprocess.Popen([sys.executable,'-m','engram','--tray'],cwd={directory!r})"
    return subprocess.list2cmdline([str(pythonw), "-c", launch])


def set_startup(enabled: bool) -> None:
    """Set the current user's Engram startup opt-in on Windows."""
    if sys.platform != "win32":
        raise OSError("Engram startup registration is available only on Windows")
    import winreg

    if enabled:
        command = _startup_command()
        if len(command.encode("utf-16-le")) // 2 > 260:
            raise ValueError("The Engram launch command exceeds the Windows Run entry limit")
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "Engram", 0, winreg.REG_SZ, command)
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, "Engram")
        except FileNotFoundError:
            pass


def idle(seconds=60):
    """User input time and GetTickCount are wrapping, unsigned millisecond ticks."""
    if sys.platform != "win32":
        return False

    class LastInput(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    info = LastInput(ctypes.sizeof(LastInput), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return False
    elapsed = (ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xffffffff
    return elapsed >= seconds * 1000
