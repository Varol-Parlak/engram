"""Own the local service, Windows tray, and dedicated Engram browser window."""
import ctypes
from ctypes import wintypes
import json
import logging
from pathlib import Path
import subprocess
import sys
import time
import webbrowser

from . import windows
from .web_server import EngramWebServer


_SPI_GETWORKAREA = 0x0030
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010


def find_app_browser() -> str | None:
    """Locate Microsoft Edge (preferred on Windows 11) or Chrome for chromeless --app mode."""
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ]
    if sys.platform == "win32":
        import winreg
        for key in (
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe",
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe",
        ):
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(hive, key) as handle:
                        value, _ = winreg.QueryValueEx(handle, None)
                        if value:
                            candidates.insert(0, Path(value))
                except OSError:
                    pass
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def _configure_profile_prefs(profile: Path) -> None:
    """Disable browser Translate prompts and clear cached app window bounds."""
    default_dir = profile / "Default"
    default_dir.mkdir(parents=True, exist_ok=True)
    prefs_path = default_dir / "Preferences"
    prefs: dict = {}
    if prefs_path.is_file():
        try:
            loaded = json.loads(prefs_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                prefs = loaded
        except (OSError, ValueError):
            prefs = {}
    prefs["translate"] = {"enabled": False}
    browser_cfg = prefs.get("browser")
    if isinstance(browser_cfg, dict):
        browser_cfg.pop("window_placement", None)
        browser_cfg.pop("app_window_placement", None)
    prefs.pop("translate_site_blocklist_with_time", None)
    prefs["translate_site_blocklist"] = ["127.0.0.1", "localhost"]
    try:
        prefs_path.write_text(json.dumps(prefs, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _centered_window_bounds(width: int = 1260, height: int = 820) -> tuple[int, int, int, int]:
    """Compute centered (x, y, width, height) inside the primary monitor work area."""
    if sys.platform != "win32":
        return 80, 60, width, height
    try:
        user32 = ctypes.windll.user32
        rect = wintypes.RECT()
        if user32.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            work_w = max(400, rect.right - rect.left)
            work_h = max(300, rect.bottom - rect.top)
            w = min(width, work_w)
            h = min(height, work_h)
            x = rect.left + (work_w - w) // 2
            y = rect.top + (work_h - h) // 2
            return x, y, w, h
    except Exception:
        pass
    return 80, 60, width, height


class _NativeWindow:
    """Only control a window belonging to a dedicated browser we started."""

    def __init__(self):
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        bind = windows._bind
        boolean, hwnd, integer = wintypes.BOOL, wintypes.HWND, ctypes.c_int
        self.callback = ctypes.WINFUNCTYPE(boolean, hwnd, wintypes.LPARAM)
        self.enumerate = bind(user32, "EnumWindows", boolean, self.callback, wintypes.LPARAM)
        self.visible = bind(user32, "IsWindowVisible", boolean, hwnd)
        self.iconic = bind(user32, "IsIconic", boolean, hwnd)
        self.owner = bind(user32, "GetWindowThreadProcessId", wintypes.DWORD, hwnd,
                          ctypes.POINTER(wintypes.DWORD))
        self.title = bind(user32, "GetWindowTextW", integer, hwnd, wintypes.LPWSTR, integer)
        self.name = bind(user32, "GetClassNameW", integer, hwnd, wintypes.LPWSTR, integer)
        self.move = bind(user32, "SetWindowPos", boolean, hwnd, hwnd, integer, integer,
                         integer, integer, wintypes.UINT)
        self.show = bind(user32, "ShowWindowAsync", boolean, hwnd, integer)
        self.focus = bind(user32, "SetForegroundWindow", boolean, hwnd)
        self.post = bind(user32, "PostMessageW", boolean, hwnd, wintypes.UINT,
                         wintypes.WPARAM, wintypes.LPARAM)

    def matches(self, hwnd, pids):
        pid = wintypes.DWORD()
        self.owner(hwnd, ctypes.byref(pid))
        if pid.value not in pids:
            return False
        title = ctypes.create_unicode_buffer(128)
        name = ctypes.create_unicode_buffer(64)
        self.title(hwnd, title, len(title))
        self.name(hwnd, name, len(name))
        return name.value == "Chrome_WidgetWin_1" and title.value == "Engram"

    def find(self, pids):
        result = None

        def visit(hwnd, _):
            nonlocal result
            if self.visible(hwnd) and self.matches(hwnd, pids):
                result = hwnd
                return False
            return True

        self.enumerate(self.callback(visit), 0)
        return result

    def restore(self, hwnd):
        self.show(hwnd, 9 if self.iconic(hwnd) else 5)  # SW_RESTORE or SW_SHOW
        self.focus(hwnd)


class _Desktop:
    def __init__(self, home, server):
        self.home = home
        self.profile = home / "ui-profile"
        self.server = server
        self.service = server.service
        self.browser = find_app_browser()
        self.native = _NativeWindow() if self.browser and sys.platform == "win32" else None
        self.bounds = _centered_window_bounds()
        self.processes = []
        self.hwnd = None
        self.launch_until = 0.0
        self.shell = None

    def _window(self):
        # A browser may hand a new window to its still-running profile process.
        self.processes = [p for p in self.processes if p.poll() is None]
        pids = {p.pid for p in self.processes}
        if self.hwnd and not self.native.matches(self.hwnd, pids):
            self.hwnd = None
        if not self.hwnd and self.native and pids:
            self.hwnd = self.native.find(pids)
            if self.hwnd:
                self.native.move(self.hwnd, None, *self.bounds, _SWP_NOZORDER | _SWP_NOACTIVATE)
                self.launch_until = 0.0
        self.service.tray_available = bool(self.shell and self.hwnd)
        return self.hwnd

    def show(self, *, search=True):
        self.service.hide_event.clear()
        if self._window():
            self.service.search_requested.set()
            self.native.restore(self.hwnd)
            return
        if self.processes and time.monotonic() < self.launch_until:
            if search:
                self.service.search_requested.set()
            return
        url = self.server.url + ("#search" if search else "")
        if self.browser:
            x, y, w, h = self.bounds
            try:
                if not self.processes:
                    _configure_profile_prefs(self.profile)
                self.processes.append(subprocess.Popen([
                    self.browser, f"--app={url}", f"--window-size={w},{h}",
                    f"--window-position={x},{y}", f"--user-data-dir={self.profile}",
                    "--disable-features=Translate,TranslateUI", "--disable-background-mode",
                    "--no-first-run", "--no-default-browser-check",
                ]))
                self.launch_until = time.monotonic() + 5
                return
            except OSError:
                logging.getLogger(__name__).warning("Could not open the dedicated browser window.")
                self.browser = None
        if not webbrowser.open(url):
            raise OSError("Could not open Engram. Install Edge or Chrome and try again.")

    def run(self, *, tray):
        try:
            self.shell = windows.start_shell(self.home, self.show, self.service.request_shutdown)
        except OSError as error:
            logging.getLogger(__name__).warning("Could not start the Windows tray: %s", error)
            self.service.notice = "Tray unavailable. Use Exit to stop Engram."
        try:
            if not (tray and self.shell):
                self.show(search=False)
            while not self.service._shutdown_event.wait(0.05):
                if self.shell:
                    self.shell.poll()
                if self.service.hide_event.is_set():
                    self.service.hide_event.clear()
                    if self.shell and self._window():
                        self.native.show(self.hwnd, 0)  # SW_HIDE keeps the page and drafts alive.
                if self.launch_until and time.monotonic() < self.launch_until:
                    self._window()
                if not self.shell and self.browser and not any(p.poll() is None for p in self.processes):
                    break
        finally:
            if self.shell:
                self.shell.close()
            if self._window():
                # Ask the app window to close gracefully, never terminate an entire browser.
                self.native.post(self.hwnd, windows._WM_CLOSE, 0, 0)


def run(home: Path, *, local_ai: bool = True, tray: bool = False) -> int:
    """Keep one service alive across window closes while a tray icon is present."""
    home = Path(home)
    with EngramWebServer(home, local_ai=local_ai) as server:
        _Desktop(home, server).run(tray=tray)
    return 0
