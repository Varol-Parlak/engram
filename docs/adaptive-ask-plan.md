# Adaptive Ask & Contextual Memory Plan

Ask should find and cite a memory even when the question uses different words, references an earlier turn, or requires synthesizing a pattern across conversations. A user who asks *"What's my passion?"* should reach the same supporting evidence as someone who asks *"What do I love and want to pursue?"* — without hardcoded topic rules.

---

## Core Goals & Scope

1. **Adapt retrieval to the evidence.** Use the local model to plan search alternatives alongside the original question, run a fast first round (batched semantic + lexical/exact merge), and answer immediately when evidence is sufficient. Only invoke LLM gap-analysis, shortlist reranking, and retry rounds when Round 1 evidence is weak or verification finds nothing or missing parts — stopping within a shared time/round budget and explaining any remaining gaps.
2. **Support exact literal lookups.** Allow the planner to request verbatim string lookups (e.g., error codes, identifiers) strictly from text supplied in the user's question, applying the exact same privacy, project, and date filters as semantic search. Keep standalone Search unchanged.
3. **Allow grounded cross-conversation inferences.** Let Ask draw tentative conclusions from patterns across independent conversations (e.g., *"Robotics seems to be a strong interest"*), clearly distinguished from direct facts and backed by multiple clickable citations. Repeated copies of the same exchange, paired replies, assistant guesses, prior Ask answers, and generated summaries never count as independent support.
4. **Index conversations in context.** Keep original messages searchable as-is, and add a separate contextual-description vector set for conversation turns that have prior same-branch context (resolving references like *"I love it"*). Use descriptions only for retrieval; always cite the original messages.
5. **Process older chats gradually.** Prioritize interactive Ask and new messages. Backfill older conversations in small idle batches via Engram's existing `WorkQueue` and `LocalJobs` scheduler, pausing under load or active Ask requests and resuming safely across restarts.
6. **Retire hardcoded Ask rules.** Move relative date windows, project/commit intent, follow-up resolution, and response-language selection into validated planner output (clamped strictly inside user filters). Remove hardcoded question templates, topic branches, synonym lists, suffix rules, keyword gates, translation triggers, and manual ranking bonuses from Ask. Keep deterministic arithmetic, verbatim quote checks, privacy exclusions, project/date filters, and shared helpers used by standalone Search.
7. **Commit incrementally.** Ship each numbered step below as a separate, tested Git commit. Keep private chat data, local model files, and unrelated files out of Git, and leave the installed desktop app untouched during development.

---

## Non-Negotiable Architectural & Privacy Invariants

- **Stdlib-only runtime:** No new third-party PyPI dependencies.
- **Read-only Ask:** `questions.respond()` never mutates `engram.sqlite` or persists questions/answers.
- **Strict privacy & scope enforcement:** Every retrieval path (semantic, lexical, literal, contextual, and follow-up rounds) must enforce `privacy_spans`, `sensitive()`, `privileged()`, `chat-history:*`, and user-selected `project` / `since` / `until` filters. The planner may narrow filters (e.g., from *"past 30 days"*) but can **never** widen them.
- **Recheck on every model call:** Keep `local_model.request_guard(current)`, `store.ai_epoch()`, and cancellation checks active between every round and model call.
- **Exact source attribution:** Every returned `source["text"]` with a `revision_id` must remain a contiguous substring of an allowed segment from `store.ai_segments(revision_id)`. Every claim citation's `quote` must match verbatim (via exact match or `_locate_verbatim_quote` span snapping) inside the text actually sent to the model.
- **No sensitive personal inferences:** Keep the existing prohibition on inferring sensitive personal facts.

---

## Architecture Decisions

### 1. Fast Round 1 + Lazy Adaptive Retries
- **Round 1 (fast path):**
  1. **Plan** (`think=False`, `temperature=0`, compact JSON): Produce alternative search queries (always keeping the original query), optional literal strings (validated as substrings of the user's question), optional narrowed `since`/`until` (resolved against `today`), optional `project`/commit scope hints, and target response language. If planning fails or returns malformed output, fall back cleanly to the original question.
  2. **Retrieve** (single-pass): Run `VectorIndex.search_many(queries, ...)` to batch `/api/embed` and score all query vectors in **one** SQLite pass, combined with lexical/literal search via reciprocal rank fusion (RRF) and deduplication.
  3. **Answer & Verify:** Pack top sources (anchoring excerpts on matched vector chunk offsets / literal match spans rather than filler-word stripping), generate claims, and run `_verify`.
- **Retry Rounds (adaptive path, only when needed):**
  - Trigger only if Round 1 retrieval confidence is weak or `_verify` returns empty / reports missing parts, and time + round budget remain.
  - Run a compact **gap-analysis + shortlist rerank** call (`think=False`, `temperature=0`) over bounded candidate source IDs to identify what is missing (e.g., an earlier turn defining *"it"*, a missing side of a comparison, or a different phrasing) and emit targeted follow-up queries or adjacent-turn lookups.
  - Stop immediately on sufficient verified support, no new candidates discovered, cancellation, privacy/epoch change, or budget exhaustion. Always reserve enough budget to answer with already-collected evidence.

### 2. Model Mode & Budget Policy
- **Helper calls stay fast:** Planner, gap-finder/reranker, and verifier **always** run with `think=False`, `temperature=0`, and tight `num_predict` caps — even when the user enables Thinking mode for the final answer.
- **Shared per-question budget:** Replace independent per-call timeouts with a shared per-question deadline and a max round cap (2–3 rounds), calibrated from Step 1 local latency measurements. Avoid redundant `/api/show` capability checks across calls within the same Ask request.

### 3. Unified Multi-Citation Claim Contract
- Replace single-citation `{text, source, quote}` with a unified schema across `engram/answer_model.py`, `_verify`, `engram/web_ui/app.js`, and `tests/rag_benchmark.py`:
  ```json
  {
    "text": "Robotics seems to be a strong interest across your chats.",
    "kind": "inference",
    "citations": [
      {"source": 2, "quote": "..."},
      {"source": 5, "quote": "..."}
    ]
  }
  ```
- **`kind: "fact"`:** Direct statement supported by 1+ verified citations.
- **`kind: "inference"`:** Tentative cross-conversation pattern requiring **at least 2 independent conversations** (deduplicated by `thread_key` and normalized exchange text before packing the 12-source context budget, excluding paired replies, duplicate imports, assistant guesses, prior Ask answers, and generated summaries).
- **Verification & UI:** `_verify` validates every quote against the exact source text sent to the model, evaluates supporting and conflicting passages together, and checks that inferences keep qualified wording (and preserve that uncertainty in follow-ups). `engram/web_ui/app.js` renders every citation as a clickable link and shows a subtle visual label distinguishing inferences from direct facts.

### 4. Contextual Indexing Scope & Background Scheduling
- **Targeted scope:** Only generate LLM contextual descriptions for **conversation turns that have prior eligible turns on the same conversation branch** (skipping standalone notes, Git commits, and initial turns, since `engram/intelligence.py`'s `_revision_document` already attaches thread titles and immediate prompt context).
- **Separate vector set + provenance:** Store contextual descriptions and their embeddings alongside (never replacing) the original `vectors.sqlite3` chunks. Record every contributing `revision_id` and its content version/digest.
- **Strict invalidation & query-time checks:** On retrieval, verify every contributor against current privacy permissions and query scope before resolving a contextual hit back to its original passage(s). Invalidate and rebuild only affected contextual entries after edits, exclusions, purges, or restores. Leave uncertain references unresolved rather than guessing.
- **Reuse `WorkQueue` + `LocalJobs`:** Schedule contextualization as a new `operation` (e.g., `"contextualize"`) in `engram/work_queue.py` (`ai_jobs`), executed one inference at a time by `engram/jobs.py` (`LocalJobs`). Prioritize interactive Ask and newly imported messages over older backfill. Pause automatically during active Ask requests, under heavy load, or when the user is active (using a lightweight Windows `GetLastInputInfo` check via `ctypes`), and report backfill progress in Status.

---

## Implementation Roadmap & Commits

Each numbered step is one tested Git commit. Steps 1–6 operate strictly on the existing index so baseline, adaptive retrieval, and contextual indexing can be compared cleanly.

### Phase 1 — Measure Misses and Plan Searches

#### Commit 1: Establish a retrieval & latency baseline
- Extend `tests/rag_benchmark.py` to record:
  - Rank of each expected source in raw retrieval and after packing.
  - Whether the right source reached the answer model.
  - Whether the final answer was verified and cited the right source.
  - Per-stage latency (planning, embedding/vector search, lexical search, answering, verification).
- Add synthetic English and Turkish cases covering paraphrases, unseen topics, exact identifiers, ambiguous references, cross-conversation patterns, conflicting accounts, and unanswerable questions. Keep any private evaluation local and out of Git.
- **Verification:** Reproduce the original retrieval miss vs. paraphrase hit on the same index. Confirm the report cleanly separates retrieval misses from answer/verification failures, and capture baseline timings to size the shared budget.

#### Commit 2: Add a local query planner
- Add a validated query planner (e.g., `engram/query_planner.py`) powered by the configured Ollama chat model (`think=False`, `temperature=0`).
- Inputs: current question, privacy-filtered recent history, `today`, available project names/aliases, and user-selected filters.
- Outputs (strictly validated as untrusted data):
  - `queries`: 1–4 alternative search phrasings (always prepending/keeping the original question).
  - `literals`: optional exact strings verified to appear verbatim in the user's question.
  - `since` / `until`: optional narrowed date bounds (clamped strictly inside user filters).
  - `scope`: optional project/commit focus hints (never widening an explicit user project filter).
  - `language`: response language cue.
- **Verification:** Test follow-ups, topic switches, English/Turkish paraphrases, exact identifiers, relative dates, and malformed/adversarial model output. Confirm fallback to the original question on planner failure, and clear error reporting + eligible evidence display if Ollama is unavailable.

---

### Phase 2 — Retrieve, Rerank, and Retry

#### Commit 3: Combine batched semantic, lexical, and exact matches
- Add `VectorIndex.search_many(queries, ...)` in `engram/vectors.py` to batch `/api/embed` and score all query vectors in a single SQLite pass with shared `_record_validator`.
- Merge semantic hits across planned queries, lexical FTS hits, and requested literal matches via RRF.
- Resolve hits to eligible original passages, keep distinct speakers and related turns together, anchor excerpt windows on matched chunk/literal spans, and deduplicate overlapping excerpts and copied exchanges (by `thread_key` + normalized text).
- Preserve project, date, privacy, and `chat-history:*` restrictions identically across all paths.
- **Verification:** Confirm a paraphrase finds evidence that ranked outside the original query's top 120; confirm an exact error code beats similar codes; confirm duplicated or excluded passages cannot enter or crowd out evidence.

#### Commit 4: Add adaptive search with shared budget
- Wire the fast Round 1 path + lazy retry loop in `engram/questions.py` with a shared per-question time budget and max round limit (calibrated from Commit 1 timings), avoiding redundant `/api/show` calls within a request.
- When Round 1 evidence is weak or verification returns empty/incomplete, run a `think=False` gap-analysis + bounded shortlist reranker (by source ID) to propose targeted follow-up queries or earlier-turn lookups.
- Stop on sufficient verified support, repeated candidate sets, cancellation, privacy/epoch change, or budget exhaustion (reserving time to answer with collected evidence).
- **Verification:** Confirm a direct fact finishes in one fast round, a harder/referential question improves on a retry round, and an unanswerable question stops without guessing. Test mid-request cancellation and privacy changes between calls.

---

### Phase 3 — Cite Conclusions and Retire Rules

#### Commit 5: Verify multi-citation claims and cross-conversation inferences
- Update `engram/answer_model.py` (`answer`, `_verify`, `_difference`) and `engram/web_ui/app.js` to the unified `{text, kind: "fact" | "inference", citations: [{source, quote}, ...]}` contract.
- Validate every quote verbatim against the exact source text sent to the model; evaluate supporting and conflicting passages together; enforce ≥2 independent conversations for `kind: "inference"` and preserve qualified wording in follow-ups.
- Update `tests/rag_benchmark.py` and existing unit tests to score multi-citation claims and inference qualification.
- **Verification:** Confirm direct facts work with one citation, cross-conversation patterns show multiple clickable citations with an inference label, duplicate imports / paired turns / assistant guesses / prior Ask answers cannot serve as independent support, and conflicting evidence limits or blocks the conclusion.

#### Commit 6: Switch Ask to the new flow and remove hardcoded interpretation
- Remove Ask's hardcoded regexes and heuristics from `engram/ask_retrieval.py`, `engram/questions.py`, and `engram/answer_model.py`: question patterns, `_FILLER`, topic/project/commit branches, synonym/suffix rules, keyword gates, `_needs_translation` triggers, `_language_hint`, `relative_start`, and manual ranking bonuses.
- Keep deterministic arithmetic (`_comparison_inputs` / `_difference`), verbatim quote checks, privacy protections, excerpt chunk-offset anchoring, and shared helpers used by standalone Search and other features.
- **Verification:** Re-run the full benchmark and test suite (`test_search`, `test_ask_retrieval`, `test_questions`, `test_answer_model`, `test_connected_answers`, `test_evidence_privacy`, `test_chat_filter`). Exercise unseen phrasings, exact strings, comparisons, follow-ups, project/commit queries, and date filters. Investigate any regressions before moving to Phase 4.

---

### Phase 4 — Add Conversational Context Gradually

#### Commit 7: Index contextual descriptions alongside original messages
- Add a contextual-description generator and separate vector storage linked to every contributing `revision_id` and its content digest.
- Scope generation to conversation turns that have prior eligible turns on the same conversation branch (using `engram/threads.py` branch traversal; skipping standalone notes, Git commits, and initial turns). Leave uncertain references unresolved.
- Query both original and contextual vectors in Ask, verifying every contributor against current privacy permissions and query scope before resolving back to original passages for citation.
- Invalidate only affected contextual entries on edits, exclusions, purges, or restores.
- **Verification:** Find the subject of *"I love it"* across turns and cite both originals. Test ambiguous subjects, sibling branches, newly excluded contributors, and confirm the original index works cleanly with zero or partial contextual entries.

#### Commit 8: Resume background contextualization safely
- Enroll contextualization as a durable `WorkQueue` operation (`"contextualize"`) in `engram/work_queue.py`, scheduled by `engram/jobs.py` (`LocalJobs`) behind interactive Ask and new-message indexing.
- Process older conversations in small idle batches, pausing under active Ask requests, heavy load, or user activity (lightweight Windows `GetLastInputInfo` check via `ctypes`), and surface backfill progress in Status.
- **Verification:** Interrupt a batch mid-run, restart, and verify completed entries survive. Run Ask during indexing, import a new message, and toggle a privacy exclusion — confirming stale work is discarded without rebuilding the original index.

---

### Phase 5 — Verify the Full App

#### Commit 9: Compare results and document the change
- Run unit tests, live local-model benchmarks (`tests/rag_benchmark.py --live`), browser UI tests, and packaged smoke tests.
- Document a side-by-side comparison of:
  1. Baseline (Commit 1)
  2. Adaptive retrieval on existing index (Commit 6)
  3. Adaptive retrieval + contextual embeddings (Commit 8)
  covering verified answer quality, missed evidence, unsupported answers, per-stage latency, and remaining failure modes.
- **Verification:** Confirm both wordings of the passion benchmark reach the same supporting evidence with zero topic-specific rules, citations open the exact passages, excluded content never leaks, and unseen topics work. Report the existing multi-line selection browser check separately if it still fails.
