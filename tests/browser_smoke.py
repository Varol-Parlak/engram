"""Run the real JavaScript, HTML and CSS with a headless Edge/Chrome and isolated data."""
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from engram.web_desktop import find_app_browser
from engram.web_server import EngramWebServer, WEB_ROOT


def exercise(server, folder, browser):
    service = server.service
    pid = service.save_project("Cedar")["id"]
    texts = ["We chose a copper roof for the greenhouse.", "We chose a yellow door."]
    inbox = folder / "inbox"
    inbox.mkdir()
    note = inbox / "windows.md"
    renamed = inbox / "moved.md"
    body = "📚 A Windows note.\r\nExclude this phrase.\r\nAnother line."
    note.write_bytes(body.encode("utf-8"))
    backup = folder / "original.sqlite3"
    service.backup(str(backup))

    def seed():
        ids = []
        for i, text in enumerate(texts, 1):
            path = f"chatgpt://conversation/test/Cedar#turn-{i}"
            ids.append(service.store.capture(path, text, origin=path, speaker="user"))
        for path in ("one", "two"):
            service.store.capture(path, "Idea: add offline map bookmarks", root=path)
        for index, text in enumerate(("We picked SQLite", "How do I make pasta?", "Boil noodles")):
            service.store.capture(f"gemini-{index}", text, origin="gemini://conversation/sample#activity",
                                  speaker="assistant" if index == 2 else "user", uncertain=False,
                                  written=f"2020-01-0{1 + int(index > 0)}T00:00:00Z")
        service.library.queue_local(ids[0], [
            dict(title="Greenhouse roof", quote=texts[0], project_id=pid, kind="decision", state="decided")
        ])
        return ids

    ids = service._run(seed)

    def answer(question, **kwargs):
        sources = [dict(revision_id=ids[i], text=texts[i], label=label, written="2026-01-01")
                   for i, label in ((1, "Door"), (0, "Roof"))]
        if "door" in question:
            claims = [dict(text=texts[1], source=1, quote=texts[1])]
        elif "roof" in question:
            claims = [dict(text="The roof is copper.", source=2, quote="copper roof"),
                      dict(text="It covers the greenhouse.", source=2, quote="for the greenhouse"),
                      dict(text="Copper is the material.", source=2, quote="copper roof")]
        else:
            claims = []
        claims = [dict(text=c.pop("text"), kind="fact", citations=[c]) for c in claims]
        if "pattern" in question:
            claims = [dict(text="You seem to prefer warm colors.", kind="inference",
                           citations=[dict(source=1, quote="yellow door"), dict(source=2, quote="copper roof")])]
        return dict(claims=claims, sources=sources)

    # Keep --dump-dom waiting for the page load event until JS has finished.
    # Test endpoints and assets exist only on this disposable server.
    done = Event()
    report = {}
    handler = server._server.RequestHandlerClass
    get, post = handler.do_GET, handler.do_POST

    def test_get(request):
        if request.path == "/__wait":
            done.wait(45)
            request._send(204, b"", "image/png")
        else:
            get(request)

    def test_post(request):
        if request.path == "/__scan" and request._auth_ok():
            action = request._body()["action"]
            if action == "rename":
                note.rename(renamed)
            elif action == "edit":
                renamed.write_bytes(b"A Windows note with a new ending.")
            elif action == "delete":
                renamed.unlink()
            service._tick_scan()
            service._tick_scan()
            request._json({"ok": True})
        elif request.path == "/__result" and request._auth_ok():
            report.update(request._body())
            request._json({"ok": True})
            done.set()
        else:
            post(request)

    assets = folder / "ui"
    shutil.copytree(WEB_ROOT, assets)
    index = assets / "index.html"
    script = Path(__file__).with_suffix(".js").read_text(encoding="utf-8")
    html = index.read_text(encoding="utf-8").replace(
        "</body>", '<img hidden src="/__wait"><script>' + script + '</script></body>')
    index.write_text(html, encoding="utf-8")
    with patch("engram.web_server.WEB_ROOT", assets), patch.object(service, "ask_question", answer), \
            patch("engram.web_server._native_dialog", side_effect=[str(inbox), str(inbox), str(backup)]), \
            patch.object(handler, "do_GET", test_get), patch.object(handler, "do_POST", test_post):
        subprocess.run([browser, "--headless=new", "--no-first-run", "--no-default-browser-check",
                        "--disable-background-networking", "--disable-extensions", "--disable-gpu",
                        f"--user-data-dir={folder / 'browser'}", "--window-size=990,690",
                        "--dump-dom", server.url], timeout=65, check=True, stdout=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not done.is_set() or report.get("error"):
        raise AssertionError(report.get("error") or "Browser did not finish the checks")
    assert service.get_state()["dark"] and service.get_status()["paused"]
    assert not service.get_review()["proposals"] and not service._shutdown_event.is_set()
    assert len(service.get_projects()["all_items"]) == 2
    assert service.get_state()["privacy_revision"] == 3
    hit, = service.search("Exclude this phrase")["results"]
    assert hit["deleted"] and hit["path"] == str(renamed) and hit["body"] == body
    start = body.index("Exclude this phrase.")
    span, = service._run(lambda: service.store.db.execute(
        "SELECT start,end FROM privacy_spans WHERE revision_id=?", (hit["id"],)).fetchall())
    assert tuple(span) == (start, start + len("Exclude this phrase."))
    filtered = service._run(lambda: service.store.ai_body(hit["id"]))
    assert "Exclude this phrase" not in filtered and "Another line" in filtered


def run():
    browser = find_app_browser()
    if not browser:
        raise RuntimeError("Install Edge or Chrome for the browser smoke test.")
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        with EngramWebServer(folder / "data", local_ai=False, background=False) as server:
            exercise(server, folder, browser)
    print("Browser smoke passed. Eight views, themes, shortcuts, capture, citations, review, connections and CRLF privacy offsets.")


if __name__ == "__main__":
    run()
