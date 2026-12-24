"""Per-user Windows installer for the packaged Engram executable.

EngramSetup.exe opens a confirmation dialog. Engram.exe in the install
directory opens the app. --portable opens the app directly with its normal
storage. --smoke-test PATH runs unattended in an existing empty directory
and writes smoke-test.ok after exercising capture and search.
"""

import argparse
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import tkinter as tk
from tkinter import messagebox

from engram.__main__ import main as run_app
from engram.app import App


def _install_path():
    return Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Engram" / "Engram.exe"


def _start_menu_link():
    # CSIDL_PROGRAMS locates the current user's Programs folder, including redirects.
    programs = ctypes.create_unicode_buffer(260)
    lookup = ctypes.windll.shell32.SHGetFolderPathW
    lookup.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.HANDLE,
                       wintypes.DWORD, wintypes.LPWSTR)
    lookup.restype = ctypes.c_long
    result = lookup(None, 2, None, 0, programs)
    if result != 0:
        raise OSError(f"Could not locate the Start menu Programs folder ({result:#x})")
    return Path(programs.value) / "Engram.lnk"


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
        $link.Description = 'Engram'
        $link.Save()
    """
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
        env=env, capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode or not link.is_file():
        raise OSError("Windows could not create the Engram Start menu shortcut.")


def _install(source, target, link):
    target.parent.mkdir(parents=True, exist_ok=True)
    link.parent.mkdir(parents=True, exist_ok=True)
    # Stage both files before changing any installed files. Each temporary
    # directory sits alongside its destination so replacement is atomic.
    with TemporaryDirectory(dir=target.parent) as exe_dir, TemporaryDirectory(dir=link.parent) as link_dir:
        staged_exe = Path(exe_dir) / target.name
        staged_link = Path(link_dir) / link.name
        shutil.copyfile(source, staged_exe)
        _write_shortcut(staged_link, target)
        staged_exe.replace(target)
        staged_link.replace(link)


def _show_installer(source, target):
    root = tk.Tk()
    root.withdraw()
    try:
        if not messagebox.askokcancel(
            "Install Engram",
            f"Install Engram for your Windows account?\n\n{target}\n\n"
            "Setup will add an Engram shortcut to the Start menu. "
            "Your startup settings will stay as they are.",
            parent=root,
        ):
            return 0
        try:
            _install(source, target, _start_menu_link())
        except (OSError, subprocess.SubprocessError) as error:
            messagebox.showerror(
                "Engram setup could not finish",
                f"{error}\n\nClose Engram if it is running, then try setup again.",
                parent=root,
            )
            return 1
        messagebox.showinfo("Engram installed", "Open Engram from the Start menu.", parent=root)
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

    root = tk.Tk()
    root.withdraw()
    try:
        app = App(root, home, shell=False)
    except Exception:
        root.destroy()
        raise

    def raise_callback_error(_kind, error, traceback):
        raise error.with_traceback(traceback)

    root.report_callback_exception = raise_callback_error
    try:
        app.store.set("roots", [str(inbox.resolve())])
        # The scanner waits for two matching observations before capturing.
        deadline = monotonic() + 10
        for _ in range(2):
            app.scan_now()
            while app.busy:
                root.update()
                if monotonic() >= deadline:
                    raise TimeoutError("Synthetic inbox scan timed out.")
                sleep(0.02)
        app.find.query.set("cobalt")
        app.find.refresh()
        match = app.find.selected()
        if (len(app.store.revisions()) != 1 or not match
                or match["offset"] != note.index("A cobalt")
                or not app.find.preview.tag_ranges("match")
                or app.jobs.queue.totals()["pending"] != 1
                or source.read_bytes().decode("utf-8") != note):
            raise RuntimeError("Synthetic note capture, classification queue or passage search failed.")
    finally:
        app.close()

    # Exercise the default web launch path as well as the Tk fallback.
    from urllib.request import ProxyHandler, build_opener
    from .web_server import EngramWebServer

    client = build_opener(ProxyHandler({}))
    with EngramWebServer(home, local_ai=False, background=False) as server:
        with client.open(server.url, timeout=10) as page:
            if server.token not in page.read().decode("utf-8"):
                raise RuntimeError("Missing web session token.")
        for asset in ("styles.css", "icons.js", "app.js", "favicon.svg"):
            with client.open(server.origin + "/static/" + asset, timeout=10) as response:
                if not response.read():
                    raise RuntimeError(f"Empty packaged asset {asset}.")

    (home / "smoke-test.ok").write_text("Engram packaged smoke test passed\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Open or install Engram.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--portable", action="store_true", help="Open Engram without installing.")
    mode.add_argument("--smoke-test", type=Path, metavar="PATH",
                      help="Test note capture and search in an existing empty directory.")
    parser.add_argument("--tray", action="store_true", help="Open Engram in the notification area.")
    parser.add_argument("--tk", action="store_true", help="Use the classic Tk desktop interface.")
    args = parser.parse_args()
    if args.smoke_test is not None:
        try:
            _smoke_test(args.smoke_test)
        except Exception as error:
            if sys.stderr is not None:
                print(f"Engram smoke test failed ({type(error).__name__}): {error}", file=sys.stderr)
            return 1
        return 0
    if args.portable or not getattr(sys, "frozen", False):
        run_app()
        return 0

    source = Path(sys.executable).resolve()
    target = _install_path()
    if source == target.resolve():
        run_app()
        return 0
    return _show_installer(source, target)
