"""Exercise a real background scan and a confirmed merge in a throwaway library."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests.desktop_smoke import launch
from tests.live_ai_smoke import wait


def run():
    with TemporaryDirectory() as tmp:
        app = launch(Path(tmp))
        try:
            for source in ("one", "two"):
                app.store.capture(source, "Idea: add offline map bookmarks", root=source)
            app.memory.scan.invoke()
            wait(app, lambda: app.memory.scanned)
            assert app.memory.findings
            with patch("engram.memory_ui.messagebox.askyesno", return_value=True):
                app.memory.combine.invoke()
            app.root.update()
            item, = app.library.items.values()
            assert len(item["evidence"]) == 2
            assert not app.errors, app.errors
        finally:
            app.close()
    print("Connections scan and confirmed merge passed")


if __name__ == "__main__":
    run()
