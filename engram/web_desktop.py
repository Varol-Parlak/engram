"""Launch Engram's modern minimalist web UI inside a native app window."""
from pathlib import Path
import subprocess
import sys
import time
import webbrowser

from .web_server import EngramWebServer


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


def run(home: Path, *, local_ai: bool = True) -> int:
    """Start the local server and open Engram in a dedicated chromeless window."""
    home = Path(home)
    profile = home / "ui-profile"
    profile.mkdir(parents=True, exist_ok=True)
    with EngramWebServer(home, local_ai=local_ai) as server:
        browser = find_app_browser()
        if browser:
            args = [
                browser,
                f"--app={server.url}",
                "--window-size=1260,820",
                f"--user-data-dir={profile}",
                "--disable-features=TranslateUI",
                "--no-first-run",
                "--no-default-browser-check",
            ]
            proc = subprocess.Popen(args)
            while proc.poll() is None and not server.service._shutdown_event.is_set():
                time.sleep(0.25)
            if proc.poll() is None:
                proc.terminate()
        else:
            webbrowser.open(server.url)
            while not server.service._shutdown_event.is_set():
                time.sleep(0.25)
    return 0
