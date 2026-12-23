# Engram

A local Windows notebook for finding and organizing Turkish and English text. This is a development build. The week-long phone trial and evaluation with private notes are still pending.

## Use the desktop app

Run `python -m engram` from this directory. In **Status**, choose a folder containing UTF-8 text or Markdown. No folders are selected initially. The first folder is the phone inbox. Set exclusion patterns such as `private/**` before adding a folder. Sync is external. Keep files available offline and use a provider you trust.

Engram checks approved folders about every five seconds and waits for two stable observations before reading. Search opens stored passages, including historical and deleted versions. Dates marked ? come from filesystem timestamps. Use Ctrl+Alt+Space anywhere on Windows, Ctrl+L in the app and Down to enter the results. Closing to the tray keeps capture running. **Exit** stops it.

Local data lives in `%LOCALAPPDATA%\Engram`. Protect it with disk encryption. Automatic snapshots keep up to seven daily copies on the same disk while running on AC without heavy load. Use **Back up** to keep a separate copy elsewhere. **Restore** saves the previous database, pauses capture and requires choosing sources again.

## Run the spike

Use Python 3.12 or later with SQLite and Tk. No accounts or model downloads are required.

```powershell
python -m unittest discover -v
python -m tests.desktop_smoke
python -m engram.benchmark --split tune
python -m engram.benchmark
```

The [field trial](docs/trial.md) describes how to measure capture, search and review with private data. Keep real notes, exports, application data and backups outside this repository.
