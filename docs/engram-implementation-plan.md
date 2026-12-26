# Engram implementation sequence and release checks

[Engram’s memory and classification redesign](engram-memory-redesign.md)

Start from `a712240` on `codex/qwen-gpu`. The first milestone tests whether the model can select complete thoughts, recover implicit projects and preserve the speaker’s intent. Use a temporary library until the checks for automatic writes pass.

## 1. Establish the baseline and test the risky assumption

**Outcome.** Compare the current app with a local model that sees the complete thought, relevant projects and nearby decisions. Keep production data unchanged.

Use `engram/benchmark.py`, `tests/rag_benchmark.py` and `docs/trial.md` to reproduce the current scores. Save model identity, settings, prompt version and dataset version with each result. Keep the current examples as regression tests.

Create fresh English, Turkish and mixed-language cases. Keep entire conversations, project families, revisions and repeated imports together on one side of the development and evaluation split. Include notes where no memory is warranted. Label expected source spans, speaker, action, project or no project, existing target, state, relation and acceptable uncertainty before tuning.

Compare four runs on the same development cases. Start with the current classifier, add surrounding context, add project candidates, then add relevant corrections. Keep generation settings fixed. Inspect both recovered items and extra suggestions. Keep the final evaluation set untouched until the design is frozen.

**Exit check.** Show which change fixes each failure. Include “Cedar won’t start,” “Check if sync is enabled,” a suggestion followed by clear agreement, an ambiguous reply on another branch and one sentence containing a decision and two tasks.

## 2. Preserve evidence and protect private passages

**Outcome.** Every memory and relationship can be traced to the allowed passages that support it. Keep SQLite and the existing event history. No separate graph service is required.

Extend `store.py`, `conversations.py`, `threads.py` and `library.py` with stable source, revision and message identities. Retain parent links and the active branch where supplied. Keep speaker, reported speaker, written time, capture time and date uncertainty separate. For older imports with missing ancestry, avoid inferring agreement from neighboring turn numbers.

Give each claim and relationship a stable ID. Allow several source spans per claim and several claims per span. Store how each span contributes, such as proposal, adoption, observation, verification or contradiction. Treat summaries as derived material. Retain the model and prompt version responsible for each change.

Use one eligibility check for all AI access. Apply it before embedding, selecting neighboring text, building profiles, retrieving feedback or constructing Ask prompts. Maintain the link from each source span to derived data. A new exclusion invalidates dependent work and blocks late results. Retain only the identifiers needed to enforce forgetting.

**Exit check.** Forget one fact while Ask is running. Check direct hits, overlapping excerpts, cached answers, derived views, feedback examples, duplicate imports and rebuilt indexes. The original remains manually searchable. Unrelated permitted facts remain usable. Credentials and excluded text must never enter a model request.

## 3. Make model work resumable

**Outcome.** A restart, missing model or failed request cannot lose a capture, silently use a rules classifier or apply an update twice.

Replace the shared processed flag with durable work records by source revision, operation and policy version. Record pending work with the capture or derive it reliably from saved captures. Record accepted changes and successful completion together. A valid empty result means no memory was needed. A malformed answer or one where every candidate failed validation must remain visible for recovery.

Update `jobs.py` and `web_server.py`. Track generation and embedding availability separately. Prioritize interactive Ask over short background batches while giving pending work regular turns. Use bounded retries for temporary failures. Isolate bad inputs and show a reason and Retry control. Invalidate old requests when the model, privacy settings or library changes.

Replace the rules fallback in background review and Reprocess. Retire the runtime switch between rules and model hints. Keep controls for capture and background AI work separate. Audit `interpret.py`, `policy.py`, `memory.py` and `patterns.py` so Connections and optional automation cannot assign meaning by keywords. Keep literal search, structured parsing, privacy checks and historical event replay.

**Exit check.** Stop Ollama before capture, during inference and before a write. Restart Engram, then restore the model. Verify each result appears once. Repeat with only Nomic unavailable. Confirm a broken input never prevents the next note from running.

## 4. Classify a complete thought in context

**Outcome.** A note can produce zero, one or several useful memories. Titles and status changes remain grounded in the original text.

Replace the changed-sentences-only input in `Library.prompt`. Use a whole note when possible. For longer material, overlap adjacent passages and mark which passages are new and which provide context only. Include relevant earlier turns on the same branch. A later confirmation can refer to a prior suggestion without creating it twice.

Use `intelligence.py` to shortlist relevant project profiles, previous items and active correction examples. Start with up to three project candidates and reserve space for the current input and output first. Include aliases, descriptions, recent relevant work, existing decisions and enough context to distinguish similarly named projects. Let the model return no project. Validate all returned IDs against the supplied candidates.

Ask the local model to decide lasting value, then kind, state, speaker, project, relationship and action. Start with one structured request per context window. Ask for short cited support and unresolved uncertainty. A second check is useful only for cases where it measurably improves risky decisions. Treat stored instructions as quoted data.

Program checks validate structure, evidence, permissions and identity. Remove automatic semantic overrides for words such as “maybe,” “if” or “won’t.” A precise quoted label can name a feature. An instruction embedded inside a quoted message cannot authorize a change.

**Exit check.** Test overlapping names, several projects in one note, a project switch in a follow-up, a standalone personal fact, an assistant suggestion and an explicit adoption. Verify a batch boundary cannot hide the sentence that settles a choice.

## 5. Connect memories and apply reversible changes

**Outcome.** Engram can create, update, link, attach evidence, skip or request review. Each task retains an independent state and history.

Use stable item IDs in `library.py` and a replayable collection of relationships. Support links such as belongs to, adopts, implements, blocks, addresses and supersedes. Associate a decision with the question and scope it settles. A switch from A to B and back to A creates three dated decisions. A repeated mention of the current choice adds evidence only.

Use separate fields for kind, status and evidence strength. Cover ideas, tasks, decisions, facts, preferences, constraints, goals, problems and attributed solutions. Support open, postponed, completed and cancelled tasks. Reopening returns an item to open. Keep Likely complete as an assessment on unfinished work. Preserve older types and their history.

At write time, recheck the target, source, chronology, exclusions, corrections and permitted transition. Validate each proposed operation independently. A stale target returns to review. Never convert a failed update into a fresh item. Use stable identities for each operation so overlapping windows and retries do not duplicate it.

Record which fields and evidence each automatic action changed. Undo through a new event that reverses only those contributions. Preserve later edits and prevent immediate reapplication. If later work depends on the change, preview the effect and ask for review.

**Exit check.** Repeat the same multi-item import, reverse a decision, reopen one task and undo an automatic completion after a manual rename. Check that related tasks and other projects retain their IDs, status and corrections.

## 6. Build profiles, feedback and answers from the same evidence

**Outcome.** The dashboard, project timeline, Connections, generated Markdown and Ask agree about what happened and what remains open.

Update profiles from the project folder binding, local commit IDs, README revisions and linked memories. Use `monitor.py`, `web_server.py` and `timeline.py` to summarize new observations. Keep old branch observations historical. Do not infer a release or a personal decision from a commit subject.

Use the local activity record to retrieve examples of corrections. Keep exact edits binding on the affected field. Treat other examples as guidance. Deduplicate repeated evidence, distinguish ordinary preferences from sensitive facts and remove withdrawn evidence from profiles and examples.

In `web_ui/app.js`, show the current item, proposed action, dates, sources and reason for review. Offer update, attach evidence, choose another target, create separately or dismiss when appropriate. In Activity, expose each change, evidence and undo. In `dashboard.py` and `views.py`, count a task once and show uncertain progress without hiding it.

In `ask_retrieval.py` and `answer_model.py`, identify the requested subject, speaker, time and condition. Retrieve eligible sources and relevant graph neighbors. Check that each answer addresses the question and preserves the speaker’s intent. Accept a clear fragment or paraphrased question. For comparisons, cite every input and verify the requested calculation. If only part is supported, answer that part and identify what is missing.

**Exit check.** Ask the same questions before and after adoption, correction, reversal and forgetting. Check both languages, the original wick and porcelain cases, arithmetic comparisons and abstention when only a proposal exists. An exact quote that supports the wrong claim fails.

## 7. Upgrade existing libraries and release gradually

**Outcome.** Existing libraries open with their history intact. The user controls when older material is analyzed.

Create a verified pre-upgrade backup. Extend schema validation, migration and explicit restore paths in `store.py` for versions 1, 2 and the new version. Preserve source and item IDs, quotes, dates, manual edits, old labels, locks, dismissals and undo history. Update exports, purge, view generation and Windows restore guards. Keep rebuilds deterministic and free of model calls.

Start with newly captured material and known unfinished jobs. Offer an optional historical pass by source, project, date range or entire eligible library. Preview counts, exclusions and estimated cost based on a local sample. Support pause, resume and cancellation. Preserve newer decisions. Reuse eligible unchanged vectors. A new embedding policy invalidates affected cached inputs.

During restore, reconcile available local exclusions with the backup before any AI job runs. On a different device or when exclusion history is unavailable, keep AI paused and explain the gap. Older backups and external exports may contain material that was later forgotten.

Run the new classifier against disposable libraries first. Compare proposed changes without applying them. Enable automatic actions by category only after their checks pass. For a failing category, keep extraction available for review. A rollback stops new writes, preserves a copy of the current library and restores a compatible snapshot with privacy exclusions reapplied before AI resumes.

**Exit check.** Upgrade and restore old and new fixtures. Interrupt a large rescan and resume it. Confirm Ask remains responsive, exclusions survive and old work cannot publish after a restore. Run the unit suite, live bilingual checks, desktop smoke tests and disposable Windows package smoke test.

## Release scorecard

These are recommended release targets. They are not measured results. Use at least 100 fresh examples in each language, plus mixed conversations. Include empty cases, conflicting evidence and similar projects. Reserve whole source families for final evaluation. Report counts, denominators and uncertainty for each language and operation. Expand thin samples before enabling automation.

| Measure | Initial acceptance target |
| --- | --- |
| Useful memories | At least 90% of proposed items are useful and at least 90% of labeled useful items are found. Match each expected claim once. |
| Project assignment | At least 95% of assignments identify the correct project. Report coverage and incorrect assignment of standalone memories separately. |
| Kind and lifecycle | At least 90% of matched items have the correct kind and exact state. Score likely completion separately. |
| Automatic changes | At least 98% correct for action, target, state and source role together. Report how many eligible cases were automated and how many went to review. |
| Critical errors | Zero observed false commitments, false closures or reopens, protected-field overwrites, duplicate writes or privacy leaks in the release suite. A failure blocks the affected automatic action. |
| Ask | At least 90% complete supported answers on fresh answerable questions. At least 95% correct abstentions on unsupported ones. Require valid source links and check meaning by hand. |
| Everyday use | Compare median and slowest 5% of response times, review load per 100 notes, queue delay and missed memories against the same local baseline. Target a median review time under 15 seconds. |

Include a seven-day local trial before broad release. Audit a sample of skipped material as well as accepted and rejected suggestions. Track misses, redundant reviews and incorrect automatic actions. Keep raw trial content local. Synthetic results alone cannot establish reliability for real personal history.
