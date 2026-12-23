# Engram

A local Windows notebook for finding and organizing Turkish and English text. This is a development build. The week-long phone trial and evaluation with private notes are still pending.

## Use the desktop app

Run `python -m engram` from this directory. In **Status**, choose a folder containing UTF-8 text or Markdown. No folders are selected initially. The first folder is the phone inbox. Set exclusion patterns such as `private/**` before adding a folder. Sync is external. Keep files available offline and use a provider you trust.

Engram checks approved folders about every five seconds and waits for two stable observations before reading. Search opens stored passages, including historical and deleted versions. Dates marked ? come from filesystem timestamps. Use Ctrl+Alt+Space anywhere on Windows, Ctrl+L in the app and Down to enter the results. Closing to the tray keeps capture running. **Exit** stops it.

Local data lives in `%LOCALAPPDATA%\Engram`. Protect it with disk encryption. Automatic snapshots keep up to seven daily copies on the same disk while running on AC without heavy load. Use **Back up** to keep a separate copy elsewhere. **Restore** saves the previous database, pauses capture and requires choosing sources again.

## Organize

Add project names, aliases and descriptions in **Projects**. Select a search result and choose **File passage** for manual filing. Enable **Review hints** in Status to process captured notes with offline rules. Open **Review** to compare each suggestion with the source and accept, edit, keep unfiled or dismiss it. **Activity** includes undo and lists dependent changes first. Reprocess is explicit and retains prior decisions.

**Rebuild views** replays saved events and recreates the search index and Markdown in the local data folder under `Views`. The app saves edits to generated pages separately and asks before replacing them. Keep personal writing in separate files such as `Notes.md` under an approved source folder.

## Test and measure

Use Python 3.12 or later with SQLite and Tk. No accounts or model downloads are required.

```powershell
python -m unittest discover -v
python -m tests.desktop_smoke
python -m engram.benchmark --split tune
python -m engram.benchmark
```

The [field trial](docs/trial.md) describes how to measure capture, search and review with private data. Keep real notes, exports, application data and backups outside this repository.
