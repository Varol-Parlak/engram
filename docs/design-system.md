# Engram Design System

A minimalist, monochrome-first desktop design system for Engram (Tkinter / ttk on Windows 11), inspired by Google Antigravity's calm utilitarian clarity and anti-slop principles from `pbakaus/impeccable` and `Leonxlnx/taste-skill` (`minimalist-ui`).

## Core Principles

1. **Monochrome first, accent with restraint.**
   Surfaces, borders, tabs, headings, and primary buttons live on a neutral graphite/alabaster scale. Color appears only for focus rings, inline citations/links, active text matches, and progress indicators.
2. **Flat hairlines over depth effects.**
   Separate regions with whitespace and crisp `1px` hairlines. Avoid nested boxes, beveled borders, drop shadows, dark navy banner headers, gradients, glows, and emoji decoration.
3. **Typography carries hierarchy.**
   Use Windows 11 `Segoe UI Variable` (with safe `Segoe UI` fallbacks) across four distinct roles plus `Cascadia Mono` (fallback `Consolas`) for technical strings, keyboard shortcuts, and exclusion globs.
4. **Native Windows 11 chrome.**
   Match the OS titlebar caption, text, and window border to the active palette via DWM attributes (`DWMWA_USE_IMMERSIVE_DARK_MODE`, `DWMWA_BORDER_COLOR`, `DWMWA_CAPTION_COLOR`, `DWMWA_TEXT_COLOR`). Enable per-monitor DPI awareness in `engram/__main__.py` before creating the Tk root window.

## Banned Patterns ("AI Slop")

- Dark navy or saturated brand-color header bars detached from the workspace canvas.
- Multi-hue gradients, glowing accents, neon borders, or frosted/glass overlays.
- Heavy drop shadows or thick rounded pill containers around list rows and metrics.
- Nested `TLabelframe` boxes inside cards inside panes.
- Hardcoded `#ffffff` / `#192a40` colors inside view modules (always draw from `appearance.PALETTES` or ttk styles).
- Classic Win98 arrowed `tk.Scrollbar` widgets inside `ScrolledText` (always use `appearance.ScrollableText` or slim arrowless `ttk.Scrollbar`).
- Emojis in chrome, headings, buttons, or empty states.
- Generic filler copy that does not guide a concrete workflow action.

## Color Tokens

| Token | Light ("Alabaster Paper") | Dark ("Antigravity Obsidian") | Role |
|---|---|---|---|
| `workspace` | `#F8F9FA` | `#111215` | Unified window canvas, header, footer, titlebar |
| `surface` | `#FFFFFF` | `#17191D` | Cards, tables, reading surfaces, text inputs |
| `surface_subtle` | `#F1F3F5` | `#1D2026` | Table headers, quiet badges, hover wells |
| `text` | `#111318` | `#ECEEF2` | Primary ink, titles, active tab labels |
| `muted` | `#5F6672` | `#8E95A2` | Secondary labels, metadata, inactive tabs |
| `border` | `#E4E7EC` | `#262A32` | Structural `1px` hairlines & dividers |
| `border_strong` | `#CFD5DF` | `#343944` | Button and input borders |
| `control` | `#FFFFFF` | `#1D2026` | Secondary button idle fill |
| `hover` | `#EEF0F3` | `#252932` | Secondary/ghost button hover |
| `pressed` | `#E2E6EC` | `#2E333E` | Button active/pressed fill |
| `disabled` | `#9AA2B0` | `#5C6370` | Disabled foreground |
| `accent` | `#14161B` | `#ECEEF2` | Primary monochrome button fill |
| `accent_hover` | `#262A33` | `#FFFFFF` | Primary button hover |
| `accent_pressed` | `#0B0D10` | `#D7DBE3` | Primary button pressed |
| `on_accent` | `#FFFFFF` | `#111215` | Primary button text |
| `tab_indicator` | `#14161B` | `#ECEEF2` | Selected underline tab bar (`2px`) |
| `focus` | `#1A73E8` | `#7CACF8` | Keyboard focus ring |
| `link` | `#1A73E8` | `#7CACF8` | Citations, clickable sources, headings |
| `progress` | `#1A73E8` | `#7CACF8` | Indexing & search progress bars |
| `selection` | `#E8F0FE` | `#223047` | Selected rows & text selection |
| `match` | `#FEF0C7` | `#4A3B19` | Search match & citation quote highlight |
| `match_text` | `#543900` | `#FDE6A8` | Text over match/quote highlight |
| `scroll` | `#D0D5DD` | `#353B45` | Slim scrollbar thumb |
| `scroll_active` | `#98A2B3` | `#525A68` | Slim scrollbar thumb hover/pressed |

## Typography Ramp

Resolved at runtime via `appearance.resolve_fonts(root)`:

| Role | Preferred Family | Fallback | Size |
|---|---|---|---|
| Display / Title (`Title.TLabel`) | `Segoe UI Variable Display Semib` | `Segoe UI Semibold` | `17pt` |
| Metric (`Metric.TLabel`) | `Segoe UI Variable Display Semib` | `Segoe UI Semibold` | `24pt` |
| Wordmark (`Wordmark.TLabel`) | `Segoe UI Variable Display Semib` | `Segoe UI Semibold` | `13.5pt` |
| Heading (`Heading.TLabel`, `CardHeading.TLabel`) | `Segoe UI Variable Text Semibold` | `Segoe UI Semibold` | `12pt` |
| Body (`TLabel`, `Treeview`) | `Segoe UI Variable Text` | `Segoe UI` | `9.5pt` |
| Reading surfaces (`ScrollableText`) | `Segoe UI Variable Text` | `Segoe UI` | `10pt`–`10.5pt` |
| Tabs & Buttons | `Segoe UI Variable Text Semibold` | `Segoe UI Semibold` | `9.5pt` |
| Overline Section (`Section.TLabel`, `CardSection.TLabel`) | `Segoe UI Variable Small Semibol` | `Segoe UI Semibold` | `8pt` |
| Table Heading (`Treeview.Heading`) | `Segoe UI Variable Small Semibol` | `Segoe UI Semibold` | `8.5pt` |
| Monospace (`Mono.TLabel`, shortcuts, globs) | `Cascadia Mono` | `Consolas` | `9pt` |

## Spacing & Layout Conventions

- Window outer margin: `20px` horizontal across header, tab strip, workspace views, and footer.
- Between major cards or panes: `12px`–`16px`.
- Card internal padding: `12px`–`16px`.
- Dividers: `appearance.divider(parent, orient="horizontal" | "vertical")` (`1px` `Divider.TFrame`).
- Reading areas: `appearance.ScrollableText` (wraps a `1px` `Panel.TFrame`, borderless `tk.Text`, and slim arrowless `ttk.Scrollbar`; highlights outer frame with `PanelFocus.TFrame` on keyboard focus).
- Single-line primary action per view uses `Accent.TButton`; secondary actions use `TButton`; quiet chrome utilities use `Ghost.TButton`.
- Minimum window size `990x690` must show all 8 tabs hittable on one row and all `Status` footer actions without clipping.
