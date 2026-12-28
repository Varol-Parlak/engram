# Engram

A local Windows notebook for finding and organizing Turkish and English notes, AI conversations and projects. This is a development build. Real export compatibility and day-to-day use still need validation.

Engram uses one desktop interface for normal and tray launches. It opens a dedicated Edge or Chrome window when available and falls back to your default browser. A local Python service manages the library, capture, AI jobs and Windows tray. It serves the interface on this PC only. Upgrading uses the existing library, settings and pending jobs. Remove the old `--tk` option from any custom shortcuts. See the [release plan](plan.md) for outstanding checks.

## Import AI conversations

Use **Import chats** in the sidebar or press Ctrl+I. Select a local JSON file or supported ZIP. Engram reports how many messages it added, recognized as duplicates, skipped or failed to read. It records dates, thread identity when supplied, and speaker roles. **Conversations** searches transcripts and filters by provider. Select a turn to open the saved source. Branches appear in parent-first order. Gemini activity entries without thread information appear individually.

Supported inputs include ChatGPT mapping exports, Claude chat messages, English and Turkish Gemini activity and messages with explicit roles. Import reads text only. It excludes hidden, system, tool and summary records in recognized formats. Missing IDs make it harder to distinguish edited, repeated and reordered messages. Review the coverage report before assuming an export is complete.

For **Gemini**, select the Google Takeout ZIP containing `My Activity/Gemini Apps/My Activity.json` or `Etkinliğim/Gemini Uygulamaları/Etkinliğim.json`. Engram saves prompts and available reply text from the JSON. It groups messages by unambiguous Gemini chat links and orders them by activity time. Entries with missing or conflicting links appear individually. Events such as feedback and Canvas updates count as skipped. Some exports contain prompts only.

**Large exports** — Select the original ZIP directly, including a 500 MB export. Engram opens recognized JSON files such as `conversations.json`, numbered parts like `conversations-000.json`, and activity exports inside the ZIP. It leaves attachments alone and never extracts the archive. Standalone JSON works too.

Engram first reads each JSON document to the end to check it, then reads it again to save the messages in batches. The first pass can take time before any messages appear. A malformed document is skipped and counted as a failure. Other readable members can still import. If interrupted, select the same file again. Check the counts in the import report, especially skipped and failed entries. In the web interface, choose **View conversations** when you're ready to load the transcripts. Browsing and searching a large library can use more memory than importing it.

The reader streams top-level lists and lists under `conversations` or `activities`. It keeps each individual conversation together so branch order, parent links and message identities can be resolved. Memory use depends on the largest conversation and bookkeeping such as repeated anonymous messages. The limits are 2 GiB per ZIP, 4 GiB per JSON and 4 GiB of recognized expanded JSON combined, 50,000 archive members, and 16 MiB of ZIP directory data. One array entry or individual field of a standalone root object can contain up to 134,217,728 JSON characters. ZIP64 central directories, HTML, and media are unsupported. Import saves supported text, while Ask still selects a limited set of passages for each question.

## Local AI

Engram connects to Ollama on `127.0.0.1:11434`. Start Ollama with `nomic-embed-text:latest` installed for semantic retrieval and `qwen3.5:9b` for answers and review. Engram uses local models, leaves model storage in place and never downloads weights. Word search and manual filing work with Ollama stopped.

Open **Status → Model settings** to select an installed chat model and set context length, batch size, temperature and thinking. **Refresh** checks Ollama again. Preferences are saved with the library and apply to subsequent requests. Changing generation settings leaves existing Nomic embeddings intact. Turn thinking on for complex questions when the selected model supports it. Review extraction always runs with thinking off.

The Qwen3.5 9B default requests all 33 layers on GPU, an 8,192-token context, batch size 128 and temperature 0. Placement depends on the runner and available memory. **Status** shows the loaded context, placement and model VRAM reported by Ollama, with a warning for partial or complete CPU fallback. If memory is tight, try a smaller context. Ollama can evict an idle model while loading another. A subsequent search loads Nomic again without rebuilding the index.

Ask keeps the original question and asks your local model for alternative phrasings, a language cue and any narrower filters. It searches those phrasings together and can look up exact strings copied from the question. Word search remains available while embeddings rebuild. If evidence is weak or incomplete, Ask can try one more search, including earlier conversation turns. Planning and verification run with thinking off. With thinking enabled, a separate reasoning pass drafts an answer before the citation check.

For larger contexts, check `ollama ps` with both models loaded, inspect the server log for actual offloaded layers and cache type, and check free device memory with `nvidia-smi`. Flash Attention and KV cache precision belong to the Ollama server. Engram leaves those settings alone. A 32,768-token context can benefit from a server using Flash Attention and a quantized KV cache. Compare answer quality and headroom before adopting lower precision.

* **Search** combines conversation titles and passages, English and Turkish word forms, bilingual concepts and Nomic vectors. Rare search terms carry more weight. A quoted phrase searches the literal sequence, ignoring case and accents. The word results appear first while the vector lookup runs.
* **Ask Engram** (Ctrl+K) answers questions in English or Turkish using your library. Choose a project and dates to narrow the evidence. Try “What changed in the last month?” or “Son bir ayda neler değişti?” Select any citation to inspect its original passage. Engram checks every quote against the excerpt sent to the model. A **Possible pattern** requires support from at least two distinct conversations. The model can still misinterpret evidence. Follow-ups use recent conversation context. Clear the session to start over. Ask sessions are held in memory and excluded from the searchable library.
* **Connections → Find connections** displays recorded links and repeated wording. Compare the passages before combining evidence. **Projects → Links** lists related memories and lets you reject a link. **Review → Activity** shows changes and undo history.
* **Search → Suggest** queues the selected message for local analysis. New messages enter a durable queue automatically. The classifier can extract several claims from a note, consult earlier turns on the same branch, compare up to three projects and use relevant active corrections. Assistant suggestions stay attributed to the assistant. The model may leave a note in the archive without creating a suggestion.
* **Status** shows generation and embedding health separately, along with conversation context progress. Context indexing runs one turn at a time after a minute of inactivity on AC power, yielding to interactive questions, new indexing and high system load. If Ollama stops, capture and manual search continue. Failed inputs have a reason and retry action. **Pause background AI** leaves capture and interactive questions available. **Analyze older sources** previews eligible inputs by source, project and date, with a sampled token estimate. Leave filters blank for all eligible unprocessed records. You can pause, resume or cancel a pass. Auto-organize applies to new historical passes when enabled. Otherwise all suggestions from the pass go to Review.
* The sidebar and **Status** show indexing progress. Resume capture after a restore. Background indexing takes priority over automatic classification and can run on battery at 20% charge or higher. It pauses under heavy CPU load or at 95% memory use. Automatic classification waits for AC power and lower load. Use **Status → Retry indexing** after fixing a model problem.

The authoritative `engram.sqlite` contains the original text and events. A separate `vectors.sqlite3` maps overlapping chunks of imported user and assistant text, reference documents, cards and reviewed items to normalized float32 vectors. Standard chunks are up to 1,400 characters with 200 characters of overlap. Version 3 of the index includes eligible conversation titles and up to 200 characters of a paired prompt when embedding replies. Engram automatically rebuilds older indexes. Citation offsets still refer to the original message. Search compares cosine similarity locally. Backups omit the disposable vector database. Ask also uses a separate table in that file containing local model descriptions, embeddings and the identifiers and digests of contributing turns. Only eligible earlier messages on the same branch provide context. Ask checks each contributor again before retrieval and cites original passages. A purge or restore clears ordinary vectors for rebuilding and prunes invalid contextual entries. Protect both files as private data.

## Project tracking

**Dashboard → Project folders** tracks one approved parent. Engram checks its direct subfolders on launch and about every five minutes while running on AC under low load. **Check now** requests an immediate scan. **Status → Pause capture** suspends monitoring. Relative exclusions apply here too. For example, `private/**` skips a project and `**/.git/**` skips history. Keep note folders and tracked project folders separate.

Each project can supply one UTF-8 README of up to 2 MB and up to 100 recent commits reachable from the current local Git HEAD per scan. Commit records contain hashes, dates and subjects. Git must be on PATH. Linked worktrees, external object stores and unavailable history are skipped. No remote fetch, code indexing or project commands are involved. New snapshots preserve history and edits to project cards. Stopping tracking retains existing data. **Status → Index projects** offers a one-time import of cards and READMEs.

**Dashboard** lists active projects, open tasks and unfinished ideas. **Projects → Timeline** shows a factual overview, dated activity and linked evidence. Forgotten work includes open tasks and unfinished ideas inactive for at least 30 days. **Likely complete** stays open. Project observations can suggest that assessment on existing work. A Git subject cannot verify a release or close a task. Commits outside the latest observed checkout window remain historical.

## Use the desktop app

Open `dist\EngramSetup.exe` from a local build or run `python -m engram` from this directory. Exit the running tray app before upgrading. Setup installs a per-user copy and updates the Desktop and Start menu shortcuts to launch that copy. Use `EngramSetup.exe --portable` to skip installation. Both modes use the same local library. Builds are unsigned.

Press F1 for shortcuts, Ctrl+1 through Ctrl+8 for the tabs in order, or Ctrl+Tab to cycle through them. Ctrl+Shift+D switches between light and dark mode. Engram remembers this preference.

In **Status**, choose a folder containing UTF-8 text or Markdown. No folders are selected initially. The first folder is the phone inbox. Set exclusion patterns such as `private/**` before adding a folder. Sync is external. Keep files available offline and use a provider you trust.

Engram checks approved folders about every five seconds and waits for two stable observations before reading. Search keeps historical and deleted versions available. A question mark indicates an estimated date. When a note moves, Search shows its current path alongside the original source. After a capture change, run **Find connections** again to compare the updated library.

Use Ctrl+Alt+Space anywhere on Windows, Ctrl+L in the app and Down to enter the results. Browser tabs may reserve some shortcuts.

Run `python -m engram --tray` or `EngramSetup.exe --tray` to start in the Windows notification area. When the tray is available, **Hide** or Escape keeps your current page and drafts in the dedicated window. Closing the window keeps capture and AI running, and reopening from the tray loads a fresh page. Use **Exit** in the sidebar or tray to stop Engram completely. In a fallback browser, use **Exit** before closing the tab.

Local data lives in `%LOCALAPPDATA%\Engram`. Protect it with disk encryption. Automatic snapshots keep up to seven daily copies on the same disk while running on AC without heavy load. Use **Back up** to keep a separate copy elsewhere. **Restore** saves the previous database, pauses capture and requires choosing sources again.

A scan can miss intermediate changes between observations, or files removed before sync finishes.

## Organize

Add project names, aliases and descriptions in **Projects**. Select a search result and choose **File passage** for manual filing. In **Review**, compare a proposed action with its dated sources and the existing item. Accept, edit, dismiss or choose another target. You can attach evidence without changing the item, or create a separate memory. **Activity** shows the changed fields and supporting quotes. Undo preserves independent later edits and identifies dependencies.

After review, the local model can suggest a limited set of everyday preferences covering work times, note formats, planning, navigation, appearance and workspace. These require independent user records on separate days. Inferences are labeled and require review.

**Rebuild views** replays saved events and recreates the search index and Markdown in the local data folder under `Views`. The app saves edits to generated pages separately and asks before replacing them. Keep personal writing in separate files such as `Notes.md` under an approved source folder.

## Import, export and removal

**Export** writes original texts, JSON metadata, events, reviewed items and Markdown pages into a new directory. Use **Back up** for a restorable SQLite snapshot. The default database and exports contain readable private text.

**Purge source** in Search permanently removes a captured source and all of its revisions and evidence. It suppresses future imports from that path. Original files, sync providers, personal edits, exports, pre-restore copies and backups can retain copies. Purge has no undo.

To keep the original searchable, highlight text in Search and choose **Exclude selection from AI**. You can also forget an item or a supporting passage in Projects or Review. Engram blocks that span and normalized copies from AI, invalidates in-flight work, clears Ask history and rebuilds derived views. A paraphrase may still be a separate source. Use **Remember again** on an eligible later statement to admit new evidence. The old copies stay excluded. Credential detection is conservative and can miss unfamiliar formats. Keep secrets outside approved folders.

Opening a v1 or v2 library creates a verified `*.pre-v3-*.db` backup before upgrading. For rollback, pause capture and background AI, let current readers finish and use **Restore** with a compatible snapshot. Engram saves a pre-restore copy, resets automation permissions and combines the local exclusion history with the backup. If it cannot verify continuity, AI stays paused until **Status → Review privacy and resume AI**. Original archives, prior backups and exports may retain excluded text. Keep those copies private.

## Optional automation

In **Status → Automation**, choose **Use chats for Search and Ask only** to stop automatic memory extraction from imported chats. Existing chat suggestions leave Review and pending extraction jobs stop. Turning the switch off restores those suggestions and resumes unfinished work. Saved memories and individual **Suggest** requests are separate. The original text stays local for retrieval and citations.

**Keep one-off questions in history only** checks existing and newly imported chats for short, standalone English and Turkish questions, such as “How do I make pasta?” The filter checks wording and project names and generally keeps exchanges with long explanations, code blocks or technical plans searchable. It can still miss a question or hide a useful exchange. Both sides stay in **Conversations** and are excluded from Search, Ask, embeddings and memory suggestions. If Ask finds no active evidence, it can report how many history-only messages matched without showing them or sending them to a model. Use **Include in search** or **Keep in history only** on a conversation to override its setting. Explicit choices persist across reimports. Turning off the filter stops new automatic selections. Original text remains in backups and exports.

For a deeper, one-time pass over a Gemini Takeout import, run `python -m engram.chat_filter` from the project on Windows with local Ollama and `qwen3.5:9b`. It classifies eligible exchanges in English and Turkish, including asides inside longer threads. It pairs prompts and replies by chat and timestamp, supplies neighboring prompt snippets and keeps uncertain results searchable. Existing exclusions and explicit choices are respected. The first command only reports counts and saves hashes and labels in `%LOCALAPPDATA%\Engram\chat-filter.sqlite3`. Rerun it to resume.

Exit Engram from the tray and run `python -m engram.chat_filter --apply` to apply a completed pass. Engram verifies the checkpoints, saves a private `before-qwen-filter-*.sqlite3` backup and prunes affected context entries and clears the ordinary vector index for rebuilding on launch. Open the updated app to start indexing. In **Conversations**, use **Include exchange in search** on either side of a hidden exchange to restore the pair without changing other exchanges. The Qwen pass is separate from the automatic short-question check.

Choose **Status → Automation → Auto-organize** to process existing and future background suggestions. The setting starts off in new libraries and resets after restore. Search and indexing work independently of review.

Engram checks quoted evidence and attribution before saving a new memory or attaching matching evidence. It only uses a suggested project when its name or alias appears unambiguously in the passage. Otherwise the memory goes to **Projects → Unfiled**. Assistant reports keep their attribution. The classifier can still make mistakes. Use **Review → Activity** to inspect and undo automatic filing.

**Review** groups suggestions by project or target and kind. Changes to existing claims, conflicting evidence, uncertain user claims, and individual suggestions requested through **Search → Suggest** stay here. **Optional** shows unresolved assistant-only suggestions that would make no change to an existing memory. You can leave them there indefinitely. Switching off auto-organize returns them to the combined queue and keeps already filed memories.

With auto-organize off, separate permissions for individual actions still require 100 qualifying active human reviews with at most two corrections or dismissals and explicit opt-in. See the [release scorecard](docs/memory-results.md) for known classification limitations.

## Test and measure

Use Python 3.12 or later with SQLite and Tk for native file pickers and installer prompts. The browser smoke test requires Edge or Chrome. The optional Windows smoke test briefly opens a dedicated window and registers the search shortcut. Exit any running copy before testing the shortcut. These checks use disposable libraries and require no accounts or model downloads.

```powershell
python -m unittest discover -v
python -m tests.ask_smoke
python -m tests.browser_smoke
python -m tests.windows_smoke
python -m engram.benchmark --split tune
python -m engram.benchmark
python -m tests.rag_benchmark
```

Run `python -m engram.benchmark --live` for the legacy Qwen baseline and `python -m engram.benchmark --current` for the current classifier on the original labels. Offline rules and the old Qwen classifier remain available for regression comparisons only. Use `python -m tests.connected_benchmark` for the live connected-answer probes. The [release scorecard](docs/memory-results.md) includes the bilingual cases.

**Review → Local trial** starts an optional seven-day measurement window. Review time measures elapsed time while the selected proposal is displayed, including pauses before you act. Up to 500 date and duration pairs stay in local settings. Open the report again to inspect skipped inputs. The read-only command `python -m engram.trial PATH_TO_ENGRAM_SQLITE` reports aggregates and sampled revision IDs. No real trial data belongs in this repository.

For live local models, run `python -m engram.calibration`, `python -m tests.live_ai_smoke` and `python -m tests.ask_smoke --live`. Run `python -m tests.rag_benchmark --live` to compare retrieval on the same bilingual cases with and without Nomic, check cited answers against expected facts and measure abstentions. The live run simulates a partial backfill on short threads. Add `--json` to inspect source ranks, stage timings, wording and quotes. See the [adaptive Ask comparison](docs/adaptive-ask-results.md). These use synthetic inputs in temporary libraries. The [field trial](docs/trial.md) describes how to measure capture, search and review with private data. Keep real notes, exports, application data and backups outside this repository.

## Build on Windows

Use a Windows CPython installation with Tk. The packaging dependency is only needed for building. The build runs unit and desktop tests before packaging, then runs the executable with a disposable profile.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\build.ps1
```

To remove the installed app, use **Status** to disable sign-in launch if enabled, exit Engram, then remove the Engram Desktop and Start menu shortcuts and `%LOCALAPPDATA%\Programs\Engram\Engram.exe`. Keep the separate library folder unless you intend to remove the saved data too.
