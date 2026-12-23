# Engram

A local Windows notebook for finding and organizing Turkish and English notes, AI conversations and projects. This is a development build. Real export compatibility and day-to-day use still need validation.

## Import AI conversations

Use **Import AI conversations** at the top of the window. Select a local JSON file or supported ZIP. Engram reports how many messages it added, recognized as duplicates, skipped or failed to read. It records dates, thread identity when supplied, and speaker roles. Select a result and choose **Conversation** to view the surrounding turns. Branches appear in parent-first order. Use the Source filter to narrow results by provider or conversation title.

Supported inputs include ChatGPT mapping exports, Claude chat messages, English and Turkish Gemini activity prompts and messages with explicit roles. Import reads text only. It excludes hidden, system, tool and summary records in recognized formats. Activity exports may include only prompts. Missing IDs make it harder to distinguish edited, repeated and reordered messages. Review the coverage report before assuming an export is complete.

ZIP import reads recognized conversation or activity JSON entries directly. Limits are 64 MiB per JSON, 128 MiB combined expanded JSON, 256 MiB per archive, 2,048 members and 2 MiB of directory information. For larger or ZIP64 archives, choose the individual supported JSON files. HTML and media are unsupported.

## Local AI

Engram uses Ollama on `127.0.0.1:11434`. It never downloads models or sends prompts to a cloud provider. Start Ollama with `nomic-embed-text:latest` installed for semantic retrieval and `llama3.1:8b` for review. Word search and manual filing work with Ollama stopped.

* **Search** combines words, common Turkish endings, bilingual concepts and Nomic vectors. A quoted phrase searches the literal sequence, ignoring case and accents. The word results appear first while the vector lookup runs.
* **Status → Index projects** creates cards from immediate subfolders and snapshots their top-level README files. Existing descriptions are preserved. No recursive project watcher is added.
* **Ask Llama** sends the selected user message to local inference. To review new user messages in the background, enable **Review hints** and **Use Llama 3.1 8B for review hints**. Assistant messages, project READMEs and messages flagged as sensitive stay out of Llama review. A generated suggestion needs a matching quote and human approval. The model can miss information.
* **Status** shows indexing progress. Resume capture after a restore. Automatic indexing waits for AC power and lower load. Use **Retry indexing** after fixing a model problem.

The authoritative `engram.sqlite` contains the original text and events. A separate `vectors.sqlite3` maps overlapping chunks of imported user and assistant text, reference documents, cards and reviewed items to normalized float32 vectors. Standard chunks are up to 1,400 characters with 200 characters of overlap. Search compares cosine similarity locally. Backups omit the disposable vector database. A purge or restore clears the index for rebuilding. Protect both files as private data.

## Use the desktop app

Open `dist\EngramSetup.exe` from a local build or run `python -m engram` from this directory. Setup asks before installing a per-user copy and Start menu shortcut. Use `EngramSetup.exe --portable` to skip installation. Both modes use the same local library. Builds are unsigned.

In **Status**, choose a folder containing UTF-8 text or Markdown. No folders are selected initially. The first folder is the phone inbox. Set exclusion patterns such as `private/**` before adding a folder. Sync is external. Keep files available offline and use a provider you trust.

Engram checks approved folders about every five seconds and waits for two stable observations before reading. Search opens stored passages, including historical and deleted versions. Dates marked ? come from filesystem timestamps. Use Ctrl+Alt+Space anywhere on Windows, Ctrl+L in the app and Down to enter the results. Closing to the tray keeps capture running. **Exit** stops it.

Local data lives in `%LOCALAPPDATA%\Engram`. Protect it with disk encryption. Automatic snapshots keep up to seven daily copies on the same disk while running on AC without heavy load. Use **Back up** to keep a separate copy elsewhere. **Restore** saves the previous database, pauses capture and requires choosing sources again.

A scan can miss intermediate changes between observations, or files removed before sync finishes.

## Organize

Add project names, aliases and descriptions in **Projects**. Select a search result and choose **File passage** for manual filing. Clear the Llama checkbox to use offline rules for hints. Open **Review** to compare suggestions with their source and accept, edit, keep unfiled or dismiss them. **Activity** includes undo and lists dependent changes first. **Reprocess** explicitly runs the rules again and retains prior decisions.

**Rebuild views** replays saved events and recreates the search index and Markdown in the local data folder under `Views`. The app saves edits to generated pages separately and asks before replacing them. Keep personal writing in separate files such as `Notes.md` under an approved source folder.

## Import, export and removal

**Export** writes original texts, JSON metadata, events, reviewed items and Markdown pages into a new directory. Use **Back up** for a restorable SQLite snapshot. The default database and exports contain readable private text.

**Purge source** in Search permanently removes a captured source and all of its revisions and evidence. It suppresses future imports from that path. Original files, sync providers, personal edits, exports, pre-restore copies and backups can retain copies. Purge has no undo.

## Optional automation

All additions start in review. **Status → Automation** shows separate counts and switches for explicitly labeled local ideas and notes. Each requires at least 100 qualifying human reviews with no more than two changes or dismissals. Hints must also be enabled. Ambiguous or conflicting suggestions, updates, tasks, decisions, and chat imports still require review. Automatic changes appear in **Review → Activity** and can be undone. Restoring resets the switches.

## Test and measure

Use Python 3.12 or later with SQLite and Tk. No accounts or model downloads are required.

```powershell
python -m unittest discover -v
python -m tests.desktop_smoke
python -m tests.ai_desktop_smoke
python -m engram.benchmark --split tune
python -m engram.benchmark
```

For live local models, run `python -m engram.calibration` and `python -m tests.live_ai_smoke`. Both use synthetic inputs. The [field trial](docs/trial.md) describes how to measure capture, search and review with private data. Keep real notes, exports, application data and backups outside this repository.

## Build on Windows

Use a Windows CPython installation with Tk. The packaging dependency is only needed for building. The build runs unit and desktop tests before packaging, then runs the executable with a disposable profile.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\build.ps1
```

To remove the installed app, use **Status** to disable sign-in launch if enabled, exit Engram, then remove the Engram Start menu shortcut and `%LOCALAPPDATA%\Programs\Engram\Engram.exe`. Keep the separate library folder unless you intend to remove the saved data too.
