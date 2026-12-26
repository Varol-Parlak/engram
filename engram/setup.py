"""Per-user Windows installer for the packaged Engram executable.

EngramSetup.exe opens a confirmation dialog. Engram.exe in the install
directory opens the app. --portable opens the app directly with its normal
storage. --tray starts it hidden, including from a portable copy.
--smoke-test PATH runs unattended in an existing empty directory
and writes smoke-test.ok after exercising capture and search.
"""

import argparse
from contextlib import ExitStack
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import messagebox

from engram.__main__ import main as run_app


def _install_path():
    return Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Engram" / "Engram.exe"


def _shortcut_path(folder):
    # Resolve the current user's shell folders, including redirected Desktops.
    directory = ctypes.create_unicode_buffer(260)
    lookup = ctypes.windll.shell32.SHGetFolderPathW
    lookup.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.HANDLE,
                       wintypes.DWORD, wintypes.LPWSTR)
    lookup.restype = ctypes.c_long
    result = lookup(None, folder, None, 0, directory)
    if result != 0:
        raise OSError(f"Could not locate a Windows shortcut folder ({result:#x})")
    return Path(directory.value) / "Engram.lnk"


def _install_for_user(source):
    # CSIDL_PROGRAMS and CSIDL_DESKTOPDIRECTORY.
    _install(source, _install_path(), _shortcut_path(2), _shortcut_path(0x10))


def _write_shortcut(link, target):
    # Pass paths as environment data so quoting and PowerShell metacharacters
    # in a Windows profile name do not change the script.
    env = dict(os.environ, ENGRAM_SHORTCUT=str(link), ENGRAM_TARGET=str(target))
    powershell = (Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell"
                  / "v1.0" / "powershell.exe")
    script = """
        $ErrorActionPreference = 'Stop'
        $shell = New-Object -ComObject WScript.Shell
        $link = $shell.CreateShortcut($env:ENGRAM_SHORTCUT)
        $link.TargetPath = $env:ENGRAM_TARGET
        $link.WorkingDirectory = Split-Path -LiteralPath $env:ENGRAM_TARGET
        $link.IconLocation = "$env:ENGRAM_TARGET,0"
        $link.Description = 'Engram'
        $link.Save()
    """
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
        env=env, capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode or not link.is_file():
        raise OSError("Windows could not create an Engram shortcut.")


def _install(source, target, *links):
    target.parent.mkdir(parents=True, exist_ok=True)
    # Stage all files before replacing anything. Fresh links clear old Python arguments.
    with TemporaryDirectory(dir=target.parent) as exe_dir, ExitStack() as stack:
        staged_exe = Path(exe_dir) / target.name
        shutil.copyfile(source, staged_exe)
        staged = {}
        for link in links:
            link.parent.mkdir(parents=True, exist_ok=True)
            folder = stack.enter_context(TemporaryDirectory(dir=link.parent))
            staged[link] = Path(folder) / link.name
            _write_shortcut(staged[link], target)
        staged_exe.replace(target)
        for link, shortcut in staged.items():
            shortcut.replace(link)


def _show_installer(source, target):
    root = tk.Tk()
    root.withdraw()
    try:
        if not messagebox.askokcancel(
            "Install Engram",
            f"Install Engram for your Windows account?\n\n{target}\n\n"
            "Setup will create or update the Engram shortcuts on the Desktop and Start menu. "
            "Your startup settings will stay as they are.",
            parent=root,
        ):
            return 0
        try:
            _install_for_user(source)
        except (OSError, subprocess.SubprocessError) as error:
            messagebox.showerror(
                "Engram setup could not finish",
                f"{error}\n\nClose Engram if it is running, then try setup again.",
                parent=root,
            )
            return 1
        messagebox.showinfo("Engram installed", "Open Engram from the Desktop or Start menu.", parent=root)
        return 0
    finally:
        root.destroy()


def _smoke_test(home):
    if not home.is_dir() or any(home.iterdir()):
        raise ValueError("The smoke test requires an existing empty directory.")
    inbox = home / "inbox"
    inbox.mkdir()
    source = inbox / "test.md"
    note = "Synthetic Engram smoke test.\r\nA cobalt lighthouse marks the harbor."
    source.write_bytes(note.encode("utf-8"))

    from urllib.request import ProxyHandler, Request, build_opener
    from .web_server import EngramWebServer

    client = build_opener(ProxyHandler({}))
    library = home / "library"

    def api(path, data=None):
        body = None if data is None else json.dumps(data).encode("utf-8")
        request = Request(server.origin + "/api/" + path, data=body, headers={
            "X-Engram-Token": server.token, "Origin": server.origin, "Content-Type": "application/json",
        })
        with client.open(request, timeout=10) as response:
            return json.load(response)

    with EngramWebServer(library, local_ai=False, background=False) as server:
        with client.open(server.url, timeout=10) as page:
            if server.token not in page.read().decode("utf-8"):
                raise RuntimeError("Missing web session token.")
        for asset in ("styles.css", "icons.js", "app.js", "favicon.svg"):
            with client.open(server.origin + "/static/" + asset, timeout=10) as response:
                if not response.read():
                    raise RuntimeError(f"Empty packaged asset {asset}.")

        api("status/folders/add", {"path": str(inbox.resolve())})
        # Two matching observations are required before capture.
        server.service._tick_scan()
        server.service._tick_scan()
        if (server.service._run(lambda: len(server.service.store.revisions())) != 1
                or server.service._run(lambda: server.service.queue.totals()["pending"]) != 1
                or source.read_bytes().decode("utf-8") != note):
            raise RuntimeError("Synthetic note capture or classification queue failed.")

    with EngramWebServer(library, local_ai=False, background=False) as server:
        results = api("search?q=cobalt")["results"]
        if (len(results) != 1 or results[0]["offset"] != note.index("A cobalt")
                or "cobalt" not in results[0]["passage"] or api("status")["ai_waiting"] != 1):
            raise RuntimeError("Synthetic passage search or queue persistence failed.")
        api("shutdown", {})
        if not server.service._shutdown_event.is_set():
            raise RuntimeError("The desktop shutdown request failed.")

    (home / "smoke-test.ok").write_text("Engram packaged smoke test passed\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Open or install Engram.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--portable", action="store_true", help="Open Engram without installing.")
    mode.add_argument("--smoke-test", type=Path, metavar="PATH",
                      help="Test note capture and search in an existing empty directory.")
    parser.add_argument("--tray", action="store_true", help="Open Engram in the notification area.")
    args = parser.parse_args()
    if args.smoke_test is not None:
        try:
            _smoke_test(args.smoke_test)
        except Exception as error:
            if sys.stderr is not None:
                print(f"Engram smoke test failed ({type(error).__name__}): {error}", file=sys.stderr)
            return 1
        return 0
    # A startup entry created from a portable copy points to that executable.
    # It must not reopen the installer when the user signs in.
    if args.portable or args.tray or not getattr(sys, "frozen", False):
        run_app(tray=args.tray)
        return 0

    source = Path(sys.executable).resolve()
    target = _install_path()
    if source == target.resolve():
        run_app(tray=args.tray)
        return 0
    return _show_installer(source, target)
