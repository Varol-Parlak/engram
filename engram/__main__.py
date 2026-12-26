import argparse
import os
from pathlib import Path
import sys

from engram import web_desktop, windows


def main(*, tray=False):
    home = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share")) / "Engram"
    home.mkdir(parents=True, exist_ok=True)
    # Two independent services must never write changes to the same library.
    with (home / "session.lock").open("a+b") as session:
        if sys.platform == "win32":
            import msvcrt
            session.seek(0)
            try:
                msvcrt.locking(session.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                if not tray and not windows.show_running(home):
                    import ctypes
                    ctypes.windll.user32.MessageBoxW(
                        None, "Engram is already running. Use the tray icon or Ctrl+Alt+Space.",
                        "Engram", 0x40,
                    )
                return
        web_desktop.run(home, tray=tray)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Open Engram.")
    parser.add_argument("--tray", action="store_true", help="Start in the Windows notification area.")
    main(tray=parser.parse_args().tray)
