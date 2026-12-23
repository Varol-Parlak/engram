import os
from pathlib import Path
import sys
import tkinter as tk

from engram.app import App


def main():
    home = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share")) / "Engram"
    root = tk.Tk()
    App(root, home, tray="--tray" in sys.argv)
    root.mainloop()


if __name__ == "__main__":
    main()
