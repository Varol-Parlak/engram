"""Optional interactive Windows check. Opens and closes a disposable Engram app window."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener

from engram import windows
from engram.web_desktop import _Desktop
from engram.web_server import EngramWebServer


def _wait(check, description, timeout=15):
    deadline = monotonic() + timeout
    while not check():
        if monotonic() >= deadline:
            raise TimeoutError(description)
        sleep(0.05)


def _exercise(app):
    server, service = app.server, app.service
    client = build_opener(ProxyHandler({}))

    def post(action):
        request = Request(server.origin + "/api/" + action, data=b"{}", headers={
            "X-Engram-Token": server.token, "Origin": server.origin, "Content-Type": "application/json",
        })
        with client.open(request, timeout=5) as response:
            response.read()

    try:
        _wait(lambda: app.shell, "Tray did not start")
        if app.processes or not windows.show_running(app.home):
            raise RuntimeError("Hidden launch or second-instance activation failed.")
        _wait(lambda: service.tray_available, "Dedicated window did not open")
        hwnd = app.hwnd
        post("hide")
        _wait(lambda: not app.native.visible(hwnd), "Window did not hide")
        with patch.object(service.search_requested, "set", wraps=service.search_requested.set) as search:
            shell = app.shell
            shell.user32.PostMessageW(shell.hwnd, windows._WM_HOTKEY, windows._HOTKEY, 0)
            _wait(lambda: search.called and app.native.visible(hwnd), "Shortcut did not restore window")
            _wait(lambda: not service.search_requested.is_set(), "Browser did not receive Search request")
        app.native.post(hwnd, windows._WM_CLOSE, 0, 0)
        _wait(lambda: not app.native.visible(hwnd), "Window did not close")
        if service._shutdown_event.is_set() or not windows.show_running(app.home):
            raise RuntimeError("Service stopped on window close.")
        _wait(lambda: app.hwnd and app.native.visible(app.hwnd), "Tray did not reopen the window")
        post("shutdown")
        if not service._shutdown_event.is_set():
            raise RuntimeError("Exit did not signal shutdown.")
    finally:
        service.request_shutdown()


def main():
    if sys.platform != "win32":
        raise RuntimeError("This check requires a Windows desktop.")
    with TemporaryDirectory() as directory:
        home = Path(directory)
        with EngramWebServer(home, local_ai=False, background=False) as server:
            app = _Desktop(home, server)
            if not app.browser:
                raise RuntimeError("Install Chrome or Edge for this check.")
            with ThreadPoolExecutor(max_workers=1) as pool, patch(
                "engram.web_desktop.webbrowser.open", side_effect=RuntimeError("No dedicated browser")
            ):
                check = pool.submit(_exercise, app)
                app.run(tray=True)
                check.result()
            for process in app.processes:
                process.wait(timeout=10)
            print(f"Windows desktop smoke passed. Global hotkey registered = {app.shell.hotkey}")


if __name__ == "__main__":
    main()
