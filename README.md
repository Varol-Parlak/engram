# Engram

A local Windows notebook for finding and organizing Turkish and English notes, AI conversations and projects. This is a development build. Real export compatibility and day-to-day use still need validation.

## Import AI conversations

Use **Import AI conversations** at the top of the window or press Ctrl+I. Select a local JSON file or supported ZIP. Engram reports how many messages it added, recognized as duplicates, skipped or failed to read. It records dates, thread identity when supplied, and speaker roles. **Conversations** searches transcripts and filters by provider. Select a turn to open the saved source. Branches appear in parent-first order. Gemini activity entries without thread information appear individually.

Supported inputs include ChatGPT mapping exports, Claude chat messages, English and Turkish Gemini activity prompts and messages with explicit roles. Import reads text only. It excludes hidden, system, tool and summary records in recognized formats. Activity exports may include only prompts. Missing IDs make it harder to distinguish edited, repeated and reordered messages. Review the coverage report before assuming an export is complete.

ZIP import reads recognized conversation or activity JSON entries directly. Limits are 64 MiB per JSON, 128 MiB combined expanded JSON, 256 MiB per archive, 2,048 members and 2 MiB of directory information. For larger or ZIP64 archives, choose the individual supported JSON files. HTML and media are unsupported.

## Local AI

Engram connects to Ollama on `127.0.0.1:11434`. Start Ollama with `nomic-embed-text:latest` installed for semantic retrieval and `qwen3.5:9b` for answers and review. Engram uses local models, leaves model storage in place and never downloads weights. Word search and manual filing work with Ollama stopped.

Open **Status → Model settings** to select an installed chat model and set context length, batch size, temperature and thinking. **Refresh** checks Ollama again. Preferences are saved with the library and apply to subsequent requests. Changing generation settings leaves existing Nomic embeddings intact. Turn thinking on for complex questions when the selected model supports it. Review extraction always runs with thinking off.

The Qwen3.5 9B default requests all 33 layers on GPU, a 16,384-token context, batch size 128 and temperature 0. Placement depends on the runner and available memory. **Status** shows the loaded context, placement and model VRAM reported by Ollama, with a warning for partial or complete CPU fallback. If memory is tight, try 8,192 tokens. Ollama can evict an idle model while loading another. A subsequent search loads Nomic again without rebuilding the index.

Ask estimates the space needed for instructions, the question, recent conversation and generation before selecting evidence. If the first vector matches are weak, Engram can translate the question locally and repeat the vector lookup. Only original records can supply citations. Key names and values can remain in the source language so you can verify them against the quote. With thinking enabled, a separate reasoning pass drafts a short answer before the citation step. If it runs out of tokens, Engram discards the draft and answers directly from the sources.

For larger contexts, check `ollama ps` with both models loaded, inspect the server log for actual offloaded layers and cache type, and check free device memory with `nvidia-smi`. Flash Attention and KV cache precision belong to the Ollama server. Engram leaves those settings alone. A 32,768-token context can benefit from a server using Flash Attention and a quantized KV cache. Compare answer quality and headroom before adopting lower precision.

* **Search** combines words, common Turkish endings, bilingual concepts and Nomic vectors. A quoted phrase searches the literal sequence, ignoring case and accents. The word results appear first while the vector lookup runs.
* **Ask Engram** (Ctrl+K) answers questions in English or Turkish using your library. Choose a project and dates to narrow the evidence. Try “What changed in the last month?” or “Son bir ayda neler değişti?” Select a citation to inspect the stored passage. Engram checks that each quote appears in its source. The model can still misinterpret evidence. Follow-ups use recent conversation context. Clear the session to start over. Ask sessions are held in memory and excluded from the searchable library.
* **Connections → Find connections** compares user passages and reviewed items using bilingual rules and available vectors. Check both sources before acting on a possible repeat, conflict, priority change or connection between projects. Dismiss a finding or confirm a repeat to combine evidence. **Review → Activity** lets you undo the combination. Matching is approximate and can miss or misclassify relationships.
* **Suggest for review** sends the selected user message to the local model. To review new user messages in the background, enable **Review hints** and **Use local model for review hints**. Assistant messages, project READMEs and messages flagged as sensitive stay out of model review. A generated suggestion needs a matching quote and human approval. Review shows which model generated each proposal, including older ones.
* The bottom bar shows indexing progress. Resume capture after a restore. Automatic indexing waits for AC power and lower load. Use **Status → Retry indexing** after fixing a model problem.

The authoritative `engram.sqlite` contains the original text and events. A separate `vectors.sqlite3` maps overlapping chunks of imported user and assistant text, reference documents, cards and reviewed items to normalized float32 vectors. Standard chunks are up to 1,400 characters with 200 characters of overlap. Search compares cosine similarity locally. Backups omit the disposable vector database. A purge or restore clears the index for rebuilding. Protect both files as private data.

## Project tracking

**Dashboard → Project folders** tracks one approved parent. Engram checks its direct subfolders on launch and about every five minutes while running on AC under low load. **Check now** requests an immediate scan. **Status → Pause capture** suspends monitoring. Relative exclusions apply here too. For example, `private/**` skips a project and `**/.git/**` skips history. Keep note folders and tracked project folders separate.

Each project can supply one UTF-8 README of up to 2 MB and up to 100 recent commits reachable from the current local Git HEAD per scan. Commit records contain hashes, dates and subjects. Git must be on PATH. Linked worktrees, external object stores and unavailable history are skipped. No remote fetch, code indexing or project commands are involved. New snapshots preserve history and edits to project cards. Stopping tracking retains existing data. **Status → Index projects** offers a one-time import of cards and READMEs.

**Dashboard** lists active projects, open tasks and unfinished ideas. **Projects → Timeline** shows a factual overview, dated activity and linked evidence. Forgotten work includes open tasks and unfinished ideas inactive for at least 30 days. These are prompts for review. Engram does not change their state automatically.

## Use the desktop app

Open `dist\EngramSetup.exe` from a local build or run `python -m engram` from this directory. Setup asks before installing a per-user copy and Start menu shortcut. Use `EngramSetup.exe --portable` to skip installation. Both modes use the same local library. Builds are unsigned.

Press F1 for shortcuts, Ctrl+1 through Ctrl+8 for the tabs in order, or Ctrl+Tab to cycle through them. Ctrl+Shift+D switches between light and dark mode. Engram remembers this preference.

In **Status**, choose a folder containing UTF-8 text or Markdown. No folders are selected initially. The first folder is the phone inbox. Set exclusion patterns such as `private/**` before adding a folder. Sync is external. Keep files available offline and use a provider you trust.

Engram checks approved folders about every five seconds and waits for two stable observations before reading. Search opens stored passages, including historical and deleted versions. Dates marked ? come from filesystem timestamps. Use Ctrl+Alt+Space anywhere on Windows, Ctrl+L in the app and Down to enter the results. Closing to the tray keeps capture running. **Exit** stops it.

Local data lives in `%LOCALAPPDATA%\Engram`. Protect it with disk encryption. Automatic snapshots keep up to seven daily copies on the same disk while running on AC without heavy load. Use **Back up** to keep a separate copy elsewhere. **Restore** saves the previous database, pauses capture and requires choosing sources again.

A scan can miss intermediate changes between observations, or files removed before sync finishes.

## Organize

Add project names, aliases and descriptions in **Projects**. Select a search result and choose **File passage** for manual filing. Clear **Use local model for review hints** to use offline rules for hints. Open **Review** to compare suggestions with their source and accept, edit, keep unfiled or dismiss them. **Activity** includes undo and lists dependent changes first. **Reprocess** explicitly runs the rules again and retains prior decisions.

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
python -m tests.rag_benchmark
```

Run `python -m engram.benchmark --live` to score the default local model's review suggestions against the same labels as the offline rules. Add `--split tune` for the development split. Only classification changes with this flag. The keyword and concept search scores still use offline search.

For live local models, run `python -m engram.calibration`, `python -m tests.live_ai_smoke` and `python -m tests.ask_smoke --live`. Run `python -m tests.rag_benchmark --live` to compare retrieval on the same bilingual cases with and without Nomic, check cited answers against expected facts and measure abstentions. Add `--json` to inspect the wording and quotes. These use synthetic inputs in temporary libraries. The [field trial](docs/trial.md) describes how to measure capture, search and review with private data. Keep real notes, exports, application data and backups outside this repository.

## Build on Windows

Use a Windows CPython installation with Tk. The packaging dependency is only needed for building. The build runs unit and desktop tests before packaging, then runs the executable with a disposable profile.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\build.ps1
```

To remove the installed app, use **Status** to disable sign-in launch if enabled, exit Engram, then remove the Engram Start menu shortcut and `%LOCALAPPDATA%\Programs\Engram\Engram.exe`. Keep the separate library folder unless you intend to remove the saved data too.
