"""Read-only transcripts for locally imported conversation turns."""

import re
import tkinter as tk
from tkinter import ttk
from urllib.parse import unquote

from . import appearance


_PROVIDERS = {"chatgpt": "ChatGPT", "claude": "Claude", "messages": "Imported messages"}
_ORIGIN = re.compile(
    r"(?P<provider>chatgpt|claude|messages)://conversation/(?P<thread>[^/?#]+)"
    r"(?:/(?P<title>[^/?#]+))?#turn-(?P<turn>[1-9][0-9]{0,18})"
)


def _title(origin):
    return " ".join(unquote(origin["title"] or "").split()) or "Untitled conversation"


def thread_label(origin: str) -> str:
    """Return readable provenance for a threaded turn."""
    parsed = _ORIGIN.fullmatch(origin)
    if parsed is None:
        return origin
    return f"{_PROVIDERS[parsed['provider']]} / {_title(parsed)} / Turn {parsed['turn']}"


def get_thread(store, revision_id: str) -> list[dict]:
    """Return the selected revision and the latest revision of each sibling turn."""
    selected = store.db.execute("SELECT origin, source_id FROM revisions WHERE id=?",
                                (revision_id,)).fetchone()
    parsed = _ORIGIN.fullmatch(selected["origin"]) if selected else None
    if parsed is None:
        return []

    # Titles can change on reimport. Match the provider and encoded thread ID.
    prefix = f"{parsed['provider']}://conversation/{parsed['thread']}"
    rows = store.db.execute("""
        SELECT r.* FROM revisions r
        WHERE substr(r.origin, 1, ?) = ? AND substr(r.origin, ?, 1) IN ('/', '#')
          AND (r.id = ? OR (r.source_id <> ?
               AND r.rowid = (SELECT MAX(rowid) FROM revisions WHERE source_id = r.source_id)))
        ORDER BY r.rowid
        """, (len(prefix), prefix, len(prefix) + 1, revision_id, selected["source_id"]))
    turns = []
    for row in rows:
        origin = _ORIGIN.fullmatch(row["origin"])
        if origin is not None:
            turns.append((int(origin["turn"]), dict(row)))
    turns.sort(key=lambda entry: entry[0])
    return [row for _, row in turns]


def branch_context(store, revision_id: str, limit=6) -> list[dict]:
    """Read earlier eligible messages connected by explicit parent links."""
    selected = store.db.execute("""
        SELECT m.*, r.rowid AS selected_row FROM revisions r JOIN message_metadata m USING(source_id)
        WHERE r.id=?
    """, (revision_id,)).fetchone()
    if selected is None:
        return []
    parent = selected["parent_id"]
    seen = {selected["message_id"]}
    turns = []
    while parent and parent not in seen and len(seen) <= limit:
        seen.add(parent)
        row = store.db.execute("""
            SELECT r.*, m.message_id, m.parent_id, m.conversation_id
            FROM message_metadata m JOIN revisions r USING(source_id)
            WHERE m.conversation_id=? AND m.message_id=? AND r.rowid < ?
            ORDER BY r.rowid DESC LIMIT 1
        """, (selected["conversation_id"], parent, selected["selected_row"])).fetchone()
        if row is None:
            break
        # A private intervening turn can change the meaning of a reply.
        if not store.ai_span(row["id"]):
            break
        turns.append(dict(row))
        parent = row["parent_id"]
    return turns[::-1]


def show_thread(parent, store, revision_id: str):
    """Open a scrollable transcript with the selected message highlighted."""
    turns = get_thread(store, revision_id)
    if not turns:
        return None
    selected = next(row for row in turns if row["id"] == revision_id)
    origin = _ORIGIN.fullmatch(selected["origin"])

    window = tk.Toplevel(parent)
    window.title("Conversation")
    window.transient(parent.winfo_toplevel())
    window.geometry("760x580")
    window.minsize(540, 360)
    window.bind("<Escape>", lambda event: window.destroy())

    panel = ttk.Frame(window, padding=(22, 18, 22, 18))
    panel.pack(fill="both", expand=True)
    fonts = appearance.resolve_fonts(window)
    p = appearance.current_palette(window)
    title = _title(origin)
    ttk.Label(panel, text=title if len(title) <= 160 else title[:159] + "…",
              wraplength=540, style="Title.TLabel").pack(anchor="w")
    ttk.Label(panel, text=f"{_PROVIDERS[origin['provider']]}  ·  {len(turns)} imported "
                          f"{'turn' if len(turns) == 1 else 'turns'}",
              style="Muted.TLabel").pack(anchor="w", pady=(3, 12))

    body = ttk.Frame(panel, style="Panel.TFrame", padding=1)
    body.pack(fill="both", expand=True)
    transcript = tk.Text(body, wrap="word", relief="flat", borderwidth=0, highlightthickness=0,
                         padx=16, pady=14, spacing2=2, background=p["surface"], foreground=p["text"],
                         selectbackground=p["selection"], selectforeground=p["text"],
                         font=fonts["reading_lg"])
    transcript._engram_framed = True
    transcript.bind("<FocusIn>", lambda _e: body.configure(style="PanelFocus.TFrame"), add=True)
    transcript.bind("<FocusOut>", lambda _e: body.configure(style="Panel.TFrame"), add=True)
    scroll = ttk.Scrollbar(body, orient="vertical", command=transcript.yview)
    scroll.pack(side="right", fill="y", padx=(0, 1), pady=1)
    transcript.configure(yscrollcommand=scroll.set)
    transcript.pack(side="left", fill="both", expand=True)
    transcript.tag_configure("heading", foreground=p["link"], font=fonts["ui_semibold"],
                             spacing1=8, spacing3=4, lmargin1=8, lmargin2=8, rmargin=8)
    transcript.tag_configure("message", spacing3=8, lmargin1=8, lmargin2=8, rmargin=8)
    transcript.tag_configure("selected", background=p["selection"], foreground=p["text"])

    for index, row in enumerate(turns):
        if index:
            transcript.insert("end", "\n")
        heading_start = transcript.index("end-1c")
        number = _ORIGIN.fullmatch(row["origin"])["turn"]
        stamp = row["written"][:10] + (" (estimated)" if row["uncertain"] else "")
        heading = f"{row['speaker'].capitalize()}  ·  Turn {number}  ·  {stamp}"
        if row["id"] == revision_id:
            heading += "  ·  Selected message"
        transcript.insert("end", heading + "\n", ("heading",))
        transcript.insert("end", row["body"] + "\n", ("message",))
        if row["id"] == revision_id:
            transcript.tag_add("selected", heading_start, "end-1c")

    transcript.tag_raise("sel")
    transcript.configure(state="disabled")
    ttk.Button(panel, text="Close", command=window.destroy).pack(anchor="e", pady=(12, 0))
    transcript.yview("selected.first")
    transcript.focus_set()
    return window
