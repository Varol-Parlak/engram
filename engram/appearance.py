"""Light and dark palettes for the desktop workspace and its reading surfaces."""
import tkinter as tk
from tkinter import ttk


HEADER = "#111f38"
FONT = ("Segoe UI", 10)
SEMIBOLD = ("Segoe UI Semibold", 10)

PALETTES = {
    "engram-light": dict(
        workspace="#f2f5fa", surface="#ffffff", text="#192743", muted="#50617a",
        border="#c8d2e1", control="#e8eef7", hover="#dce6f5", pressed="#cedcef",
        disabled="#687890", accent="#2456ba", accent_hover="#1b4499",
        accent_pressed="#17387d", on_accent="#ffffff", selection="#dce9ff",
        match="#ffebb0", match_text="#553700", scroll="#9baec8", focus="#416dd2",
    ),
    "engram-dark": dict(
        workspace="#131e31", surface="#19263d", text="#ecf1fc", muted="#b0bfd7",
        border="#3e506e", control="#253651", hover="#304565", pressed="#395378",
        disabled="#93a2bc", accent="#9bbcff", accent_hover="#b2cbff",
        accent_pressed="#81a8fb", on_accent="#12223e", selection="#304c79",
        match="#654a24", match_text="#ffe5a5", scroll="#667f9f", focus="#9bbcff",
    ),
}


def _configure_button(style, name, idle, hover, pressed, foreground, border, focus,
                      disabled_background, disabled_foreground):
    style.configure(name, background=idle, foreground=foreground, bordercolor=border,
                    lightcolor=idle, darkcolor=idle, focuscolor=focus)
    colors = [("disabled", disabled_background), ("pressed", pressed), ("active", hover), ("", idle)]
    style.map(name, background=colors, lightcolor=colors, darkcolor=colors,
              foreground=[("disabled", disabled_foreground), ("", foreground)],
              bordercolor=[("focus", focus), ("", border)])


def _configure_ttk(style, p):
    style.configure(".", font=FONT, foreground=p["text"], background=p["workspace"],
                    bordercolor=p["border"], lightcolor=p["border"], darkcolor=p["border"],
                    troughcolor=p["workspace"], focuscolor=p["focus"], insertcolor=p["text"],
                    selectbackground=p["selection"], selectforeground=p["text"])
    style.map(".", background=[], foreground=[("disabled", p["disabled"])],
              selectbackground=[], selectforeground=[])

    style.configure("Title.TLabel", font=("Segoe UI Semibold", 19))
    style.configure("Heading.TLabel", font=("Segoe UI Semibold", 13))
    style.configure("Muted.TLabel", foreground=p["muted"])
    style.configure("Card.TFrame", background=p["surface"], relief="solid", borderwidth=1)
    style.configure("Card.TLabel", background=p["surface"])
    style.configure("CardMuted.TLabel", background=p["surface"], foreground=p["muted"])
    style.configure("Metric.TLabel", background=p["surface"], font=("Segoe UI Semibold", 21))
    style.configure("TLabelframe", borderwidth=1, relief="solid", labelmargins=(4, 1, 4, 5))
    style.configure("TLabelframe.Label", font=SEMIBOLD)

    style.configure("TButton", padding=(11, 6), width=0, relief="flat", borderwidth=1,
                    font=SEMIBOLD)
    _configure_button(style, "TButton", p["control"], p["hover"], p["pressed"], p["text"],
                      p["border"], p["focus"], p["workspace"], p["disabled"])
    _configure_button(style, "Accent.TButton", p["accent"], p["accent_hover"], p["accent_pressed"],
                      p["on_accent"], p["accent"], p["focus"], p["control"], p["disabled"])
    _configure_button(style, "Header.TButton", "#213451", "#304866", "#395575", "#eef4ff",
                      "#527099", "#b2cbff", HEADER, "#93a6c2")
    _configure_button(style, "HeaderAccent.TButton", "#aec8ff", "#c4d7ff", "#98b8f7",
                      "#12223e", "#aec8ff", "#ffffff", "#283e60", "#b6c9e7")

    style.configure("TNotebook", background=p["workspace"], borderwidth=0, tabmargins=0)
    style.configure("TNotebook.Tab", font=SEMIBOLD, padding=(15, 8), borderwidth=1)
    tab_background = [("selected", p["selection"]), ("active", p["hover"]), ("", p["workspace"])]
    tab_border = [("focus", p["focus"]), ("selected", p["border"]), ("", p["workspace"])]
    style.map("TNotebook.Tab", padding=[], background=tab_background, bordercolor=tab_border,
              lightcolor=tab_background, darkcolor=tab_background,
              foreground=[("disabled", p["disabled"]), ("selected", p["accent"]), ("", p["muted"])])

    style.configure("Treeview", background=p["surface"], fieldbackground=p["surface"],
                    rowheight=32, borderwidth=1, relief="solid")
    style.map("Treeview", background=[("selected", p["selection"]), ("", p["surface"])],
              foreground=[("disabled", p["disabled"]), ("", p["text"])],
              bordercolor=[("focus", p["focus"])])
    style.configure("Treeview.Heading", background=p["control"], font=SEMIBOLD,
                    padding=(8, 6), relief="flat")
    style.map("Treeview.Heading", background=[("pressed", p["pressed"]), ("active", p["hover"])])

    for name in ("TEntry", "TCombobox"):
        style.configure(name, padding=6, fieldbackground=p["surface"],
                        background=p["control"], arrowcolor=p["text"])
        borders = [("focus", p["focus"]), ("", p["border"])]
        style.map(name, fieldbackground=[("disabled", p["workspace"]), ("", p["surface"])],
                  background=[("active", p["hover"]), ("", p["control"])],
                  foreground=[("disabled", p["disabled"]), ("", p["text"])],
                  bordercolor=borders, lightcolor=borders, darkcolor=borders,
                  arrowcolor=[("disabled", p["disabled"])])

    style.configure("TCheckbutton", indicatorbackground=p["surface"],
                    indicatorforeground=p["accent"], padding=3)
    style.map("TCheckbutton", indicatorbackground=[("disabled", p["control"]),
                                                  ("active", p["hover"])],
              indicatorforeground=[("disabled", p["disabled"])])
    for axis in ("Vertical", "Horizontal"):
        style.configure(f"{axis}.TScrollbar", background=p["scroll"], arrowcolor=p["text"],
                        arrowsize=12, relief="flat", borderwidth=0, gripcount=0)
        style.map(f"{axis}.TScrollbar", background=[("pressed", p["accent"]), ("active", p["focus"])])
        style.configure(f"{axis}.TProgressbar", background=p["accent"],
                        lightcolor=p["accent"], darkcolor=p["accent"])
    style.configure("Sash", sashthickness=6, gripcount=0)


def _style_classic(widget, p):
    if isinstance(widget, tk.Text):
        widget.configure(background=p["surface"], foreground=p["text"], insertbackground=p["text"],
                         selectbackground=p["selection"], selectforeground=p["text"],
                         highlightbackground=p["border"], highlightcolor=p["focus"],
                         borderwidth=0, highlightthickness=1)
        for tag in widget.tag_names():
            if tag in {"match", "quote"}:
                widget.tag_configure(tag, background=p["match"], foreground=p["match_text"])
            elif tag == "selected":
                widget.tag_configure(tag, background=p["selection"], foreground=p["text"])
            elif tag == "heading" or tag.startswith("citation"):
                widget.tag_configure(tag, foreground=p["accent"])
    elif isinstance(widget, tk.Scrollbar) and not isinstance(widget, ttk.Scrollbar):
        # ScrolledText creates a classic scrollbar internally.
        widget.configure(background=p["scroll"], activebackground=p["focus"],
                         troughcolor=p["workspace"], highlightthickness=0,
                         borderwidth=0, relief="flat", elementborderwidth=0)
    elif isinstance(widget, (tk.Tk, tk.Toplevel)):
        widget.configure(background=p["workspace"])
    elif isinstance(widget, ttk.Combobox):
        # Tk 8.6 creates this listbox on the first dropdown. The option database
        # handles new dropdowns, and existing ones need their colors updated.
        listbox = f"{widget}.popdown.f.l"
        if widget.tk.call("winfo", "exists", listbox):
            widget.tk.call(listbox, "configure", "-background", p["surface"],
                           "-foreground", p["text"], "-selectbackground", p["selection"],
                           "-selectforeground", p["text"])


def _style_mapped_widget(event):
    # Tk can send Map for controls created from Tcl that have no Python wrapper.
    widget = event.widget
    if isinstance(widget, (tk.Text, tk.Scrollbar, tk.Toplevel)):
        p = PALETTES.get(ttk.Style(widget).theme_use())
        if p is not None:
            _style_classic(widget, p)


def _style_window_tree(widget, p):
    _style_classic(widget, p)
    for child in widget.winfo_children():
        _style_window_tree(child, p)


def apply(root, dark: bool):
    """Apply the chosen palette to the workspace and its open windows."""
    name = "engram-dark" if dark else "engram-light"
    p = PALETTES[name]
    style = ttk.Style(root)
    if not any(theme in PALETTES for theme in style.theme_names()):
        root.bind_all("<Map>", _style_mapped_widget, add=True)
        root.option_add("*Font", "{Segoe UI} 10")
    create = name not in style.theme_names()
    if create:
        style.theme_create(name, parent="clam")
    style.theme_use(name)
    if create:
        _configure_ttk(style, p)

    for option, color in {
        "background": p["surface"], "foreground": p["text"],
        "selectBackground": p["selection"], "selectForeground": p["text"],
    }.items():
        root.option_add(f"*TCombobox*Listbox.{option}", color)
    _style_window_tree(root, p)
