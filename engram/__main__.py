import os
from pathlib import Path
import sys
import tkinter as tk
from tkinter import messagebox

from engram import appearance, web_desktop
from engram.app import App


def main():
    home = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share")) / "Engram"
    home.mkdir(parents=True, exist_ok=True)
    # Two independent projections must never write changes to the same library.
    with (home / "session.lock").open("a+b") as session:
        if sys.platform == "win32":
            import msvcrt
            session.seek(0)
            try:
                msvcrt.locking(session.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                root = tk.Tk()
                root.withdraw()
                messagebox.showinfo("Engram", "Engram is already open. Use Ctrl+Alt+Space or the tray icon.")
                root.destroy()
                return
        if "--tk" in sys.argv or "--tray" in sys.argv:
            appearance.enable_dpi_awareness()
            root = tk.Tk()
            App(root, home, tray="--tray" in sys.argv)
            root.mainloop()
        else:
            web_desktop.run(home)


if __name__ == "__main__":
    main()
