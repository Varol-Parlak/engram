"""Launch Engram's modern minimalist web UI inside a centered native app window."""
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import subprocess
import sys
import time
import webbrowser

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


def _center_window_when_ready(x: int, y: int, w: int, h: int, timeout: float = 3.0) -> None:
    """Wait briefly for the Engram Chrome/Edge app window and center it via Win32."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        deadline = time.monotonic() + timeout
        found = []

        def callback(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            title = ctypes.create_unicode_buffer(128)
            user32.GetWindowTextW(hwnd, title, len(title))
            if title.value != "Engram":
                return True
            cls = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls, len(cls))
            if cls.value == "Chrome_WidgetWin_1":
                found.append(hwnd)
                return False
            return True

        cb = enum_proc_type(callback)
        while time.monotonic() < deadline:
            found.clear()
            user32.EnumWindows(cb, 0)
            if found:
                user32.SetWindowPos(found[0], 0, x, y, w, h, _SWP_NOZORDER | _SWP_NOACTIVATE)
                return
            time.sleep(0.08)
    except Exception:
        pass


def run(home: Path, *, local_ai: bool = True) -> int:
    """Start the local server and open Engram in a centered chromeless window."""
    home = Path(home)
    profile = home / "ui-profile"
    profile.mkdir(parents=True, exist_ok=True)
    _configure_profile_prefs(profile)
    x, y, w, h = _centered_window_bounds(1260, 820)
    with EngramWebServer(home, local_ai=local_ai) as server:
        browser = find_app_browser()
        if browser:
            args = [
                browser,
                f"--app={server.url}",
                f"--window-size={w},{h}",
                f"--window-position={x},{y}",
                f"--user-data-dir={profile}",
                "--disable-features=Translate,TranslateUI",
                "--no-first-run",
                "--no-default-browser-check",
            ]
            proc = subprocess.Popen(args)
            _center_window_when_ready(x, y, w, h)
            while proc.poll() is None and not server.service._shutdown_event.is_set():
                time.sleep(0.25)
            if proc.poll() is None:
                proc.terminate()
        else:
            webbrowser.open(server.url)
            while not server.service._shutdown_event.is_set():
                time.sleep(0.25)
    return 0
