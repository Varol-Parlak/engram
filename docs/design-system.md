# Engram desktop design system

The desktop window and browser fallback use the same [HTML](../engram/web_ui/index.html), [styles](../engram/web_ui/styles.css), [icons](../engram/web_ui/icons.js) and [interactions](../engram/web_ui/app.js). The browser owns the title bar, zoom and display scaling. Windows handles the tray and global shortcut.

## Layout

- Keep all eight views in the sidebar in keyboard order. Keep search, import, status, shortcuts, theme and exit within reach.
- Use a quiet canvas, thin dividers and clear headings. Give the selected passage more room than the list of search results. Preserve line breaks in saved evidence.
- Use one primary action per task. Keep destructive actions distinct, explain their effects and ask for confirmation.
- Preserve selection and unsaved input during background refreshes. Keep keyboard focus visible, label icon buttons, and allow Escape to close a dialog before hiding the desktop window.

## Colors and type

Use CSS custom properties from `:root` and `html.dark`. Store the theme preference with the library so it applies before the window paints.

| Role | CSS properties |
| --- | --- |
| Canvas, navigation and reading areas | `--bg`, `--sidebar`, `--surface`, `--surface-2` |
| Separators and hover | `--line`, `--line-strong`, `--surface-hover` |
| Main and secondary text | `--ink`, `--ink-2`, `--muted` |
| Buttons and focus | `--primary`, `--on-primary`, `--accent` |
| Highlighted evidence | `--mark-bg`, `--mark-ink` |
| Errors, warnings and progress | `--danger`, `--warn`, `--ok` |
| Headings, body and technical strings | `--font-display`, `--font-ui`, `--font-mono` |

Use Segoe UI Variable where available and the system sans-serif fallback elsewhere. Use Cascadia Mono or Consolas for paths, keyboard hints and exclusion patterns. Use the bundled SVG icons and local fonts so the UI works offline.

## Check a change

Run `python -m tests.browser_smoke` to exercise the layout at 990 × 690 in light and dark mode. Check narrow widths, high zoom, long Turkish and English text, keyboard navigation and visible focus manually when changing layout. Run `python -m tests.windows_smoke` for the Windows tray and window lifecycle.
