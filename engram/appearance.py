"""Minimalist monochrome palettes, typography, Win11 chrome, and reading surfaces."""
import ctypes
import sys
import tkinter as tk
from tkinter import font as tkfont, ttk


# Retained for callers importing module-level constants.
HEADER = "#111318"
FONT = ("Segoe UI Variable Text", 10)
SEMIBOLD = ("Segoe UI Variable Text Semibold", 10)

PALETTES = {
    "engram-light": dict(
        dark=False,
        workspace="#f8f9fa",
        surface="#ffffff",
        surface_subtle="#f1f3f5",
        text="#111318",
        muted="#5f6672",
        border="#e4e7ec",
        border_strong="#cfd5df",
        control="#ffffff",
        hover="#eef0f3",
        pressed="#e2e6ec",
        disabled="#9aa2b0",
        accent="#14161b",
        accent_hover="#262a33",
        accent_pressed="#0b0d10",
        on_accent="#ffffff",
        tab_indicator="#14161b",
        link="#1a73e8",
        progress="#1a73e8",
        selection="#e8f0fe",
        match="#fef0c7",
        match_text="#543900",
        scroll="#e1e5eb",
        scroll_active="#b2bac7",
        focus="#1a73e8",
    ),
    "engram-dark": dict(
        dark=True,
        workspace="#111215",
        surface="#17191d",
        surface_subtle="#1d2026",
        text="#eceef2",
        muted="#8e95a2",
        border="#262a32",
        border_strong="#343944",
        control="#1d2026",
        hover="#252932",
        pressed="#2e333e",
        disabled="#5c6370",
        accent="#eceef2",
        accent_hover="#ffffff",
        accent_pressed="#d7dbe3",
        on_accent="#111215",
        tab_indicator="#eceef2",
        link="#7cacf8",
        progress="#7cacf8",
        selection="#223047",
        match="#4a3b19",
        match_text="#fde6a8",
        scroll="#2b303a",
        scroll_active="#474f5e",
        focus="#7cacf8",
    ),
}

_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_BORDER_COLOR = 34
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36


def enable_dpi_awareness():
    """Enable crisp per-monitor DPI rendering on Windows before creating Tk root."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


def _pick_family(families, *candidates):
    for name in candidates:
        if name in families:
            return name
    return candidates[-1]


def resolve_fonts(widget=None):
    """Resolve and cache the typography ramp against installed system families."""
    root = widget.winfo_toplevel() if widget is not None else None
    if root is not None:
        cached = getattr(root, "_engram_fonts", None)
        if cached is not None:
            return cached
    try:
        families = set(tkfont.families(root))
    except tk.TclError:
        families = set()
    display = _pick_family(families, "Segoe UI Variable Display Semib", "Segoe UI Semibold", "Segoe UI")
    body = _pick_family(families, "Segoe UI Variable Text", "Segoe UI")
    semibold = _pick_family(families, "Segoe UI Variable Text Semibold", "Segoe UI Semibold", "Segoe UI")
    small = _pick_family(families, "Segoe UI Variable Small Semibol", "Segoe UI Semibold", "Segoe UI")
    mono = _pick_family(families, "Cascadia Mono", "Consolas", "Courier New")
    fonts = {
        "display": display,
        "body": body,
        "semibold": semibold,
        "small": small,
        "mono": mono,
        "title": (display, 15),
        "wordmark": (display, 12),
        "metric": (display, 21),
        "heading": (semibold, 11),
        "ui": (body, 9),
        "ui_semibold": (semibold, 9),
        "tab": (semibold, 9),
        "button": (semibold, 9),
        "reading": (body, 10),
        "reading_lg": (body, 10),
        "section": (small, 8),
        "table_heading": (small, 8),
        "badge": (small, 7),
        "mono_sm": (mono, 9),
        "mono_md": (mono, 9),
        "entry_lg": (body, 12),
        "composer": (body, 11),
    }
    if root is not None:
        root._engram_fonts = fonts
    return fonts


def current_palette(widget=None):
    """Return the active palette dict for a widget."""
    if widget is None:
        return PALETTES["engram-light"]
    try:
        name = ttk.Style(widget).theme_use()
    except tk.TclError:
        name = "engram-light"
    return PALETTES.get(name, PALETTES["engram-light"])


def divider(parent, orient="horizontal", *, bg_style="Divider.TFrame"):
    """Create a crisp 1px structural hairline."""
    size = {"height": 1} if orient == "horizontal" else {"width": 1}
    frame = ttk.Frame(parent, style=bg_style, **size)
    return frame


def _colorref(hex_color):
    value = hex_color.lstrip("#")
    r, g, b = int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)
    return (b << 16) | (g << 8) | r


def apply_window_chrome(window, palette):
    """Sync the Windows 11 DWM titlebar and window border with the active palette."""
    if sys.platform != "win32":
        return
    try:
        wid = window.winfo_id()
        if not wid:
            return
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        hwnd = user32.GetParent(wid) or wid
        for attr, value in (
            (_DWMWA_USE_IMMERSIVE_DARK_MODE, 1 if palette["dark"] else 0),
            (_DWMWA_BORDER_COLOR, _colorref(palette["border"])),
            (_DWMWA_CAPTION_COLOR, _colorref(palette["workspace"])),
            (_DWMWA_TEXT_COLOR, _colorref(palette["text"])),
        ):
            setting = ctypes.c_int(value)
            dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(attr),
                ctypes.byref(setting),
                ctypes.sizeof(setting),
            )
    except Exception:
        pass


def _make_tab_image(root, fill, bottom_color, bottom_height=1, width=6, height=28):
    image = tk.PhotoImage(master=root, width=width, height=height)
    image.put(fill, to=(0, 0, width, height - bottom_height))
    image.put(bottom_color, to=(0, height - bottom_height, width, height))
    return image


def _ensure_tab_element(style, root, name, p):
    elem_name = f"Engram.{name}.tab"
    if elem_name in style.element_names():
        return elem_name
    images = getattr(root, "_engram_theme_images", {})
    idle = _make_tab_image(root, p["workspace"], p["border"], bottom_height=1)
    hover = _make_tab_image(root, p["surface_subtle"], p["border_strong"], bottom_height=1)
    selected = _make_tab_image(root, p["workspace"], p["tab_indicator"], bottom_height=2)
    images[name] = (idle, hover, selected)
    root._engram_theme_images = images
    style.element_create(
        elem_name,
        "image",
        idle,
        ("selected", selected),
        ("active", hover),
        border=(1, 1, 1, 3),
        sticky="nswe",
    )
    return elem_name


def _configure_button(style, name, idle, hover, pressed, foreground, border, focus,
                      disabled_background, disabled_foreground, border_hover=None, border_disabled=None):
    bh = border_hover or border
    bd = border_disabled or border
    style.configure(name, background=idle, foreground=foreground, bordercolor=border,
                    lightcolor=idle, darkcolor=idle, focuscolor=focus)
    colors = [("disabled", disabled_background), ("pressed", pressed), ("active", hover), ("", idle)]
    style.map(
        name,
        background=colors,
        lightcolor=colors,
        darkcolor=colors,
        foreground=[("disabled", disabled_foreground), ("", foreground)],
        bordercolor=[("disabled", bd), ("focus", focus), ("active", bh), ("", border)],
    )


def _configure_ttk(style, root, name, p, fonts):
    style.configure(
        ".",
        font=fonts["ui"],
        foreground=p["text"],
        background=p["workspace"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        troughcolor=p["surface_subtle"],
        focuscolor=p["focus"],
        insertcolor=p["text"],
        selectbackground=p["selection"],
        selectforeground=p["text"],
    )
    style.map(
        ".",
        background=[],
        foreground=[("disabled", p["disabled"])],
        selectbackground=[],
        selectforeground=[],
    )

    # Surfaces
    style.configure("Header.TFrame", background=p["workspace"])
    style.configure("Footer.TFrame", background=p["workspace"])
    style.configure("Divider.TFrame", background=p["border"])
    style.configure("Subtle.TFrame", background=p["surface_subtle"])
    style.configure("Card.TFrame", background=p["surface"], relief="solid", borderwidth=1,
                    bordercolor=p["border"], lightcolor=p["border"], darkcolor=p["border"])
    style.configure("Panel.TFrame", background=p["surface"], relief="solid", borderwidth=1,
                    bordercolor=p["border"], lightcolor=p["border"], darkcolor=p["border"])
    style.configure("PanelFocus.TFrame", background=p["surface"], relief="solid", borderwidth=1,
                    bordercolor=p["focus"], lightcolor=p["focus"], darkcolor=p["focus"])
    style.configure("CardInner.TFrame", background=p["surface"], relief="flat", borderwidth=0)

    # Typography
    style.configure("Wordmark.TLabel", font=fonts["wordmark"], background=p["workspace"],
                    foreground=p["text"])
    style.configure("Title.TLabel", font=fonts["title"], foreground=p["text"])
    style.configure("Heading.TLabel", font=fonts["heading"], foreground=p["text"])
    style.configure("CardHeading.TLabel", font=fonts["heading"], background=p["surface"],
                    foreground=p["text"])
    style.configure("Section.TLabel", font=fonts["section"], background=p["workspace"],
                    foreground=p["muted"])
    style.configure("CardSection.TLabel", font=fonts["section"], background=p["surface"],
                    foreground=p["muted"])
    style.configure("Muted.TLabel", foreground=p["muted"])
    style.configure("Card.TLabel", background=p["surface"], foreground=p["text"])
    style.configure("CardMuted.TLabel", background=p["surface"], foreground=p["muted"])
    style.configure("Metric.TLabel", background=p["surface"], foreground=p["text"],
                    font=fonts["metric"])
    style.configure("MetricCaption.TLabel", background=p["surface"], foreground=p["muted"],
                    font=fonts["ui"])
    style.configure("Badge.TLabel", background=p["surface_subtle"], foreground=p["muted"],
                    font=fonts["badge"], padding=(7, 2))
    style.configure("Mono.TLabel", font=fonts["mono_sm"], foreground=p["muted"])
    style.configure("Keycap.TLabel", font=fonts["mono_sm"], background=p["surface_subtle"],
                    foreground=p["text"], padding=(7, 2), relief="solid", borderwidth=1,
                    bordercolor=p["border"])

    style.configure("TLabelframe", borderwidth=1, relief="solid", bordercolor=p["border"],
                    lightcolor=p["border"], darkcolor=p["border"], background=p["surface"],
                    labelmargins=(6, 2, 6, 6))
    style.configure("TLabelframe.Label", font=fonts["section"], foreground=p["muted"],
                    background=p["workspace"])

    # Buttons
    style.configure("TButton", padding=(9, 4), width=0, relief="flat", borderwidth=1,
                    font=fonts["button"])
    _configure_button(style, "TButton", p["control"], p["hover"], p["pressed"], p["text"],
                      p["border_strong"], p["focus"], p["surface_subtle"], p["disabled"],
                      border_disabled=p["border"])

    style.configure("Accent.TButton", padding=(11, 4), width=0, relief="flat", borderwidth=1,
                    font=fonts["button"])
    _configure_button(style, "Accent.TButton", p["accent"], p["accent_hover"], p["accent_pressed"],
                      p["on_accent"], p["accent"], p["focus"], p["surface_subtle"], p["disabled"],
                      border_hover=p["accent_hover"], border_disabled=p["border"])

    style.configure("Ghost.TButton", padding=(9, 4), width=0, relief="flat", borderwidth=1,
                    font=fonts["button"])
    _configure_button(style, "Ghost.TButton", p["workspace"], p["hover"], p["pressed"], p["muted"],
                      p["workspace"], p["focus"], p["workspace"], p["disabled"],
                      border_hover=p["hover"], border_disabled=p["workspace"])
    style.map("Ghost.TButton",
              foreground=[("disabled", p["disabled"]), ("active", p["text"]), ("", p["muted"])])

    style.configure("Header.TButton", padding=(9, 4), width=0, relief="flat", borderwidth=1,
                    font=fonts["button"])
    _configure_button(style, "Header.TButton", p["workspace"], p["hover"], p["pressed"], p["muted"],
                      p["workspace"], p["focus"], p["workspace"], p["disabled"],
                      border_hover=p["hover"], border_disabled=p["workspace"])
    style.map("Header.TButton",
              foreground=[("disabled", p["disabled"]), ("active", p["text"]), ("", p["muted"])])

    style.configure("HeaderAccent.TButton", padding=(11, 4), width=0, relief="flat", borderwidth=1,
                    font=fonts["button"])
    _configure_button(style, "HeaderAccent.TButton", p["accent"], p["accent_hover"], p["accent_pressed"],
                      p["on_accent"], p["accent"], p["focus"], p["surface_subtle"], p["disabled"],
                      border_hover=p["accent_hover"], border_disabled=p["border"])

    # Borderless underline Notebook tabs
    tab_elem = _ensure_tab_element(style, root, name, p)
    style.layout("TNotebook", [("Notebook.client", {"sticky": "nswe"})])
    style.layout(
        "TNotebook.Tab",
        [
            (
                tab_elem,
                {
                    "sticky": "nswe",
                    "children": [
                        (
                            "Notebook.padding",
                            {
                                "side": "top",
                                "sticky": "nswe",
                                "children": [("Notebook.label", {"side": "top", "sticky": ""})],
                            },
                        )
                    ],
                },
            )
        ],
    )
    style.configure(
        "TNotebook",
        background=p["workspace"],
        borderwidth=0,
        tabmargins=(0, 0, 0, 0),
        bordercolor=p["workspace"],
        lightcolor=p["workspace"],
        darkcolor=p["workspace"],
    )
    style.configure(
        "TNotebook.Tab",
        font=fonts["tab"],
        padding=(12, 8),
        borderwidth=0,
        background=p["workspace"],
    )
    style.map(
        "TNotebook.Tab",
        padding=[],
        foreground=[("disabled", p["disabled"]), ("selected", p["text"]), ("active", p["text"]), ("", p["muted"])],
    )

    # Tables
    style.configure(
        "Treeview",
        background=p["surface"],
        fieldbackground=p["surface"],
        foreground=p["text"],
        rowheight=32,
        borderwidth=1,
        relief="solid",
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        font=fonts["ui"],
    )
    style.map(
        "Treeview",
        background=[("selected", p["selection"]), ("", p["surface"])],
        foreground=[("disabled", p["disabled"]), ("selected", p["text"]), ("", p["text"])],
        bordercolor=[("focus", p["focus"]), ("", p["border"])],
    )
    style.configure(
        "Treeview.Heading",
        background=p["surface_subtle"],
        foreground=p["muted"],
        font=fonts["table_heading"],
        padding=(10, 6),
        relief="flat",
        borderwidth=0,
        bordercolor=p["border"],
    )
    style.map(
        "Treeview.Heading",
        background=[("pressed", p["pressed"]), ("active", p["hover"])],
        foreground=[("active", p["text"]), ("", p["muted"])],
    )

    # Inputs
    for ctrl in ("TEntry", "TCombobox"):
        style.configure(
            ctrl,
            padding=(8, 5),
            fieldbackground=p["surface"],
            background=p["surface_subtle"],
            arrowcolor=p["muted"],
            foreground=p["text"],
            borderwidth=1,
            relief="solid",
            insertcolor=p["text"],
        )
        borders = [("focus", p["focus"]), ("active", p["border_strong"]), ("", p["border_strong"])]
        style.map(
            ctrl,
            fieldbackground=[("disabled", p["workspace"]), ("", p["surface"])],
            background=[("active", p["hover"]), ("", p["surface_subtle"])],
            foreground=[("disabled", p["disabled"]), ("", p["text"])],
            bordercolor=borders,
            lightcolor=borders,
            darkcolor=borders,
            arrowcolor=[("disabled", p["disabled"]), ("active", p["text"]), ("", p["muted"])],
        )

    style.configure(
        "TCheckbutton",
        indicatorbackground=p["surface"],
        indicatorforeground=p["accent"],
        padding=3,
        background=p["workspace"],
        foreground=p["text"],
    )
    style.map(
        "TCheckbutton",
        indicatorbackground=[("disabled", p["surface_subtle"]), ("active", p["hover"])],
        indicatorforeground=[("disabled", p["disabled"])],
    )
    style.configure(
        "Card.TCheckbutton",
        indicatorbackground=p["surface"],
        indicatorforeground=p["accent"],
        padding=3,
        background=p["surface"],
        foreground=p["text"],
    )
    style.map(
        "Card.TCheckbutton",
        indicatorbackground=[("disabled", p["surface_subtle"]), ("active", p["hover"])],
        indicatorforeground=[("disabled", p["disabled"])],
    )

    # Arrowless slim scrollbars
    style.layout(
        "Vertical.TScrollbar",
        [
            (
                "Vertical.Scrollbar.trough",
                {
                    "sticky": "ns",
                    "children": [("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})],
                },
            )
        ],
    )
    style.layout(
        "Horizontal.TScrollbar",
        [
            (
                "Horizontal.Scrollbar.trough",
                {
                    "sticky": "ew",
                    "children": [("Horizontal.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})],
                },
            )
        ],
    )
    for axis in ("Vertical", "Horizontal"):
        style.configure(
            f"{axis}.TScrollbar",
            background=p["scroll"],
            troughcolor=p["surface"],
            bordercolor=p["surface"],
            lightcolor=p["scroll"],
            darkcolor=p["scroll"],
            relief="flat",
            borderwidth=0,
            gripcount=0,
            width=7,
        )
        style.map(
            f"{axis}.TScrollbar",
            background=[("pressed", p["scroll_active"]), ("active", p["scroll_active"])],
            lightcolor=[("pressed", p["scroll_active"]), ("active", p["scroll_active"])],
            darkcolor=[("pressed", p["scroll_active"]), ("active", p["scroll_active"])],
        )
        style.configure(
            f"{axis}.TProgressbar",
            background=p["progress"],
            lightcolor=p["progress"],
            darkcolor=p["progress"],
            troughcolor=p["surface_subtle"],
            bordercolor=p["surface_subtle"],
            borderwidth=0,
            thickness=4,
        )

    style.configure("Sash", sashthickness=8, gripcount=0, background=p["workspace"],
                    lightcolor=p["workspace"], darkcolor=p["workspace"])
    style.configure("TPanedwindow", background=p["workspace"])


class ScrollableText(tk.Text):
    """Hairline-bordered reading surface with a slim ttk scrollbar and focus ring."""

    def __init__(self, master=None, **kw):
        frame_style = kw.pop("frame_style", "Panel.TFrame")
        self.frame = ttk.Frame(master, style=frame_style, padding=1)
        self.vbar = ttk.Scrollbar(self.frame, orient="vertical")
        self.vbar.pack(side="right", fill="y", padx=(0, 1), pady=1)

        p = current_palette(master)
        fonts = resolve_fonts(master)
        kw.setdefault("font", fonts["reading"])
        kw.setdefault("wrap", "word")
        kw.setdefault("padx", 14)
        kw.setdefault("pady", 10)
        kw.setdefault("spacing2", 2)
        kw.setdefault("spacing3", 4)
        kw.setdefault("background", p["surface"])
        kw.setdefault("foreground", p["text"])
        kw.setdefault("insertbackground", p["text"])
        kw.setdefault("selectbackground", p["selection"])
        kw.setdefault("selectforeground", p["text"])
        kw["borderwidth"] = 0
        kw["highlightthickness"] = 0
        kw["relief"] = "flat"
        kw["yscrollcommand"] = self.vbar.set

        super().__init__(self.frame, **kw)
        self._engram_framed = True
        self.pack(side="left", fill="both", expand=True)
        self.vbar.configure(command=self.yview)

        self.bind("<FocusIn>", lambda _e: self.frame.configure(style="PanelFocus.TFrame"), add=True)
        self.bind("<FocusOut>", lambda _e: self.frame.configure(style="Panel.TFrame"), add=True)

        # Forward geometry methods to the outer frame, matching tkinter.scrolledtext.
        text_meths = vars(tk.Text).keys()
        methods = vars(tk.Pack).keys() | vars(tk.Grid).keys() | vars(tk.Place).keys()
        methods = methods.difference(text_meths)
        for m in methods:
            if m[0] != "_" and m != "config" and m != "configure":
                setattr(self, m, getattr(self.frame, m))


def _style_classic(widget, p):
    if isinstance(widget, tk.Text):
        framed = getattr(widget, "_engram_framed", False)
        widget.configure(
            background=p["surface"],
            foreground=p["text"],
            insertbackground=p["text"],
            selectbackground=p["selection"],
            selectforeground=p["text"],
            borderwidth=0,
            highlightthickness=0 if framed else 1,
            highlightbackground=p["border"],
            highlightcolor=p["focus"],
        )
        for tag in widget.tag_names():
            if tag in {"match", "quote"}:
                widget.tag_configure(tag, background=p["match"], foreground=p["match_text"])
            elif tag == "selected":
                widget.tag_configure(tag, background=p["selection"], foreground=p["text"])
            elif tag == "heading" or tag.startswith("citation") or tag == "source":
                widget.tag_configure(tag, foreground=p["link"])
            elif tag == "empty":
                widget.tag_configure(tag, foreground=p["muted"])
    elif isinstance(widget, tk.Scrollbar) and not isinstance(widget, ttk.Scrollbar):
        widget.configure(
            background=p["scroll"],
            activebackground=p["scroll_active"],
            troughcolor=p["surface"],
            highlightthickness=0,
            borderwidth=0,
            relief="flat",
            elementborderwidth=0,
        )
    elif isinstance(widget, (tk.Tk, tk.Toplevel)):
        widget.configure(background=p["workspace"])
        apply_window_chrome(widget, p)
    elif isinstance(widget, ttk.Combobox):
        # Tk 8.6 creates the dropdown listbox lazily on first open.
        listbox = f"{widget}.popdown.f.l"
        if widget.tk.call("winfo", "exists", listbox):
            widget.tk.call(
                listbox,
                "configure",
                "-background", p["surface"],
                "-foreground", p["text"],
                "-selectbackground", p["selection"],
                "-selectforeground", p["text"],
            )


def _style_mapped_widget(event):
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
    fonts = resolve_fonts(root)
    style = ttk.Style(root)
    if not any(theme in PALETTES for theme in style.theme_names()):
        root.bind_all("<Map>", _style_mapped_widget, add=True)
        # Scope font defaults to classic Tk widgets so ttk style fonts always win.
        root.option_add("*Text.Font", fonts["reading"])
        root.option_add("*Listbox.Font", fonts["ui"])
        root.option_add("*Menu.Font", fonts["ui"])
        root.option_add("*TCombobox*Listbox.Font", fonts["ui"])
    create = name not in style.theme_names()
    if create:
        style.theme_create(name, parent="clam")
    style.theme_use(name)
    if create:
        _configure_ttk(style, root, name, p, fonts)

    for option, color in {
        "background": p["surface"],
        "foreground": p["text"],
        "selectBackground": p["selection"],
        "selectForeground": p["text"],
        "activeBackground": p["selection"],
        "activeForeground": p["text"],
        "borderWidth": 0,
    }.items():
        root.option_add(f"*TCombobox*Listbox.{option}", color)
    _style_window_tree(root, p)
