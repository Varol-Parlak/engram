# Milestone 0 · Field trial

This document records the historical baseline through `a712240`. See the [memory release scorecard](memory-results.md) for the new evaluation, current controls and outstanding release checks.

## Engineering decision

Proceed with a capture and search trial. Keep manual organization as the default and expose the rule-based interpreter as opt-in hints only. Real use, review timing, sync and clean-machine checks remain open.

On the initial invented evaluation half, keywords found 10/20 targets in the top three. Bilingual concept matching reached 11/20. Rules matched 8/27 expected items, with 2 of 16 assignments matching both kind and project and zero observed tentative promotions. Median proposal processing was 0.262 ms and peak traced allocations were 164 KiB under Python 3.12. These are synthetic development results. Subsequent changes measured on the same fixtures need an independent evaluation before release.

## Development build results

The later search vocabulary was expanded using missed queries. Its 20/20 measures coverage of this known fixture. Use fresh labeled notes to measure generalization. The final benchmark reports project matches separately from the stricter joint kind and project metric.

| Check | Synthetic result |
| --- | --- |
| Top three, lexical search | 10/20 |
| Top three, bilingual concept search | 20/20 |
| Matched item kind and evidence | 12/27 |
| Routed to the labeled project | 12/17 |
| Matched kind and project together | 4/17 |
| Tentative items promoted | 0 observed |
| Median interpretation time | 0.269 ms |
| Peak Python allocations during evaluation | 89 KiB |

The item and routing gates are unmet. Human review speed, the Android trial and a clean Windows installation are unmeasured. Hints are disabled by default. The optional automation switches start off and require separate, qualifying review histories in the actual library. Tests populate temporary databases only.

| Milestone | Verified engineering work | Open field check |
| --- | --- | --- |
| 0 · Prove it | Synthetic trial, reduced scope | Private labels, current tool comparison and phone delivery |
| 1 · Find | Stable reads, revisions, two-language search, desktop restart and snapshots | One week with no lost captures and independent searches |
| 2 · Organize | Nimbos scenario, correction replay, independent undo, Markdown protections and restore | Review timing and real proposal quality |
| 3 · Release | Per-user installer, executable smoke run, migration, purge and export | Clean offline PC and real sync provider behavior |
| 4 · Expand | Two sources for one item, repeatable Gemini JSON import and gated additions | Compatibility with an actual export and real qualifying reviews |
| 5 · Local models | Ollama embeddings, persisted vectors, local review suggestions and transcript navigation | Check formats against real exports |
| 6 · Calibration | Local synthetic retrieval comparison and a live bilingual suggestion check | Independent queries, private labels and actual review speed |
| 7 · Daily use | Background inference, visible indexing progress, recovery and rebuilt Windows package | Clean Windows installation, longer use and separately managed phone sync |

## Live Ollama development run

`python -m engram.calibration` searches both synthetic splits together, including five project cards. This is a harder corpus than the original 25-note evaluation. Nomic indexed 55/55 chunks at 768 dimensions. Of 20 known targets, keyword search found 10 in the top three, bilingual concepts found 19 and the final combined search found 19. Early combined ranking scored 12 because unrelated vector neighbors displaced good lexical matches. The final settings give stronger weight to lexical hits and reduce repeated results from the same revision. The same fixture guided tuning.

Median combined query time was about 29 ms with a warm model. Cold starts can take much longer. A live synthetic ChatGPT import captured a user message and assistant response. Both were searchable and the transcript showed both turns. The original model proposed the user’s tentative Turkish idea for human review. This smoke test does not establish overall interpretation accuracy.

To evaluate the current Qwen3.5 9B default, run `python -m tests.rag_benchmark --live --json`. Inspect the English and Turkish claims alongside their quotes. The automatic score checks the cited revision, visible quotation and expected answer terms. A term match alone cannot establish whether a sentence preserves the speaker, uncertainty or intended meaning.

## Local prompt evaluation

Run `python -m engram.benchmark --live` to evaluate the default Qwen3.5 9B review classifier. The default command without that flag still evaluates offline rules. Both use the same labels and require a matching category and a verbatim anchor. The live classifier selects a passage, label and subject. Engram checks the subject against the passage, keeps the full quote and assigns a project only when a single project matches by name or alias.

On the 25 evaluation notes, the earlier local AI classifier matched 9 of 27 expected items across 26 suggestions. The revised classifier matched 22 across 38 suggestions. Of 19 suggestions assigned to projects, 15 matched the expected project and 10 matched both project and category. No tentative item was promoted. Extra suggestions and incorrect assignments still require human review.

## Conversation retrieval benchmark

The comparison used Windows Python 3.12.7 and temporary libraries. Each pair compares the same corpus and scoring rules at `053db4b` and `0c904da`. The expanded run adds a split prompt and reply, title context, a user confirmation and a Markdown answer. It contains 129 messages in six synthetic conversations. The original run contains 117 messages in four conversations.

| Cases | Mode | Recall@1 | Recall@3 | Recall@10 | MRR | Complete grounded answers |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Original | Offline | 41.7% → 50.0% | 83.3% → 83.3% | 83.3% → 83.3% | 0.621 → 0.667 | — |
| Original | Live | 37.5% → 62.5% | 100% → 100% | 100% → 100% | 0.714 → 0.857 | 4/7 → 7/7 |
| Expanded | Offline | 50.0% → 62.5% | 81.3% → 87.5% | 87.5% → 87.5% | 0.667 → 0.756 | — |
| Expanded | Live | 50.0% → 75.0% | 91.7% → 100% | 100% → 100% | 0.742 → 0.909 | 8/11 → 11/11 |

Run `python -m tests.rag_benchmark` for offline retrieval. The expanded offline run tests 16 facts across 15 answerable questions. Both cross-language questions still missed without model assistance. Run `python -m tests.rag_benchmark --live` for the live subset with local `nomic-embed-text:latest` and `qwen3.5:9b`. The revised pipeline indexed 134/134 chunks, returned exact supporting quotes for 12/12 facts and abstained on both unsupported questions. Recall counts facts. MRR averages the reciprocal rank of the first matching fact per answerable question.

These fixtures guided development. Recheck with fresh examples and inspect wording, speaker attribution and time qualifiers before drawing conclusions about everyday use.

## Before testing

Keep the private dataset outside this checkout and out of synced application storage. Use the shape of [trial.json](../tests/fixtures/trial.json) with new IDs, notes and labels. Split at least 50 notes evenly, keeping versions of the same note on one side. Label each expected kind and project, tentative language and one short verbatim anchor per passage. Include negatives. Write 20 known-item queries against the evaluation half before tuning. Decide the thresholds before inspecting results.

Run `python -m engram.benchmark --dataset PATH --split tune` during development. Run once with `--split eval` for judgment. The program reports aggregate top-three counts, kind and anchor matches, project accuracy among routed proposals, false commitments, median interpretation latency and peak Python allocations. Check the meanings by hand too. An anchor match alone cannot establish correctness.

| Measure | Starting gate |
| --- | --- |
| Expected items found | ≥80% |
| Correct among proposed assignments | ≥90% |
| Tentative statements promoted | 0 |
| Known item in first three | ≥17 of 20 |
| Median human review time | <15 seconds |

## Phone and daily use

1. Record current capture habits, recent missed searches and what the current notes app misses over a week. Pick a single sync method. A relay can hold files while the PC is off. A provider may read notes unless the sync method has end-to-end encryption.
2. Use a dedicated inbox. Create one uniquely named UTF-8 Markdown or text file per capture. Keep a separate list of expected filenames, edit times and counts. Try screen locked, phone app closed, PC off, reconnect, simultaneous edits, conflict copies, rename and delete. Mark cloud files available offline.
3. Over seven days compare the phone list with stored revisions, including after restarts. Record arrival delays, missing captures, duplication, last arrival, unsuccessful searches, incorrect assignments, oldest pending proposal and seconds per review. Time at least one realistic batch. Check continued use after a month.
4. No losses and the search gate are necessary to call capture and retrieval reliable. Keep manual filing available. Keep interpretation optional if it misses either quality gate or takes too long to review. Revisit the sync method if delivery fails.

No real notes, device pairing, cloud provider selection or private exports are needed to run the synthetic checks.
