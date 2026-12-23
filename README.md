# Engram

A local Windows notebook for finding and organizing Turkish and English text. This is a development build. The week-long phone trial and evaluation with private notes are still pending.

## Use the desktop app

Open `dist\EngramSetup.exe` from a local build or run `python -m engram` from this directory. Setup asks before installing a per-user copy and Start menu shortcut. Use `EngramSetup.exe --portable` to skip installation. Both modes use the same local library. Builds are unsigned.

In **Status**, choose a folder containing UTF-8 text or Markdown. No folders are selected initially. The first folder is the phone inbox. Set exclusion patterns such as `private/**` before adding a folder. Sync is external. Keep files available offline and use a provider you trust.

Engram checks approved folders about every five seconds and waits for two stable observations before reading. Search opens stored passages, including historical and deleted versions. Dates marked ? come from filesystem timestamps. Use Ctrl+Alt+Space anywhere on Windows, Ctrl+L in the app and Down to enter the results. Closing to the tray keeps capture running. **Exit** stops it.

Local data lives in `%LOCALAPPDATA%\Engram`. Protect it with disk encryption. Automatic snapshots keep up to seven daily copies on the same disk while running on AC without heavy load. Use **Back up** to keep a separate copy elsewhere. **Restore** saves the previous database, pauses capture and requires choosing sources again.

Put a phrase in double quotes to match the exact sequence, ignoring case and accents. Unquoted search combines words, common Turkish endings and a small bilingual vocabulary. It does not translate arbitrary text. A scan can miss intermediate changes between observations, or files removed before sync finishes.

## Organize

Add project names, aliases and descriptions in **Projects**. Select a search result and choose **File passage** for manual filing. Enable **Review hints** in Status to process captured notes with offline rules. Open **Review** to compare each suggestion with the source and accept, edit, keep unfiled or dismiss it. **Activity** includes undo and lists dependent changes first. Reprocess is explicit and retains prior decisions.

**Rebuild views** replays saved events and recreates the search index and Markdown in the local data folder under `Views`. The app saves edits to generated pages separately and asks before replacing them. Keep personal writing in separate files such as `Notes.md` under an approved source folder.

## Import, export and removal

**Import Gemini** reads one local JSON file. It accepts activity records with a recognized English or Turkish prompt prefix in the title and conversations with labeled messages containing string content. See [synthetic examples](tests/test_gemini.py). Model messages are searchable and excluded from proposal generation. The report gives known date coverage, uncertain dates, duplicates, skips and failures. HTML, ZIP and unsupported formats require conversion. Compatibility with your specific export is unverified.

**Export** writes original texts, JSON metadata, events, reviewed items and Markdown pages into a new directory. Use **Back up** for a restorable SQLite snapshot. The default database and exports contain readable private text.

**Purge source** in Search permanently removes a captured source and all of its revisions and evidence. It suppresses future imports from that path. Original files, sync providers, personal edits, exports, pre-restore copies and backups can retain copies. Purge has no undo.

## Optional automation

All additions start in review. **Status → Automation** shows separate counts and switches for explicitly labeled local ideas and notes. Each requires at least 100 qualifying human reviews with no more than two changes or dismissals. Hints must also be enabled. Ambiguous or conflicting suggestions, updates, tasks, decisions, and chat imports still require review. Automatic changes appear in **Review → Activity** and can be undone. Restoring resets the switches.

## Test and measure

Use Python 3.12 or later with SQLite and Tk. No accounts or model downloads are required.

```powershell
python -m unittest discover -v
python -m tests.desktop_smoke
python -m engram.benchmark --split tune
python -m engram.benchmark
```

The [field trial](docs/trial.md) describes how to measure capture, search and review with private data. Keep real notes, exports, application data and backups outside this repository.

## Build on Windows

Use a Windows CPython installation with Tk. The packaging dependency is only needed for building. The build runs unit and desktop tests before packaging, then runs the executable with a disposable profile.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\build.ps1
```

To remove the installed app, use **Status** to disable sign-in launch if enabled, exit Engram, then remove the Engram Start menu shortcut and `%LOCALAPPDATA%\Programs\Engram\Engram.exe`. Keep the separate library folder unless you intend to remove the saved data too.
