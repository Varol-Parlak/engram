# Milestone 0 · Field trial

## Engineering decision

Proceed with a capture and search trial. Keep manual organization as the default and expose the rule-based interpreter as opt-in hints only. Real use, review timing, sync and clean-machine checks remain open.

On the initial invented evaluation half, keywords found 10/20 targets in the top three. Bilingual concept matching reached 11/20. Rules matched 8/27 expected items, with 2 of 16 assignments matching both kind and project and zero observed tentative promotions. Median proposal processing was 0.262 ms and peak traced allocations were 164 KiB under Python 3.12. These are synthetic development results. Subsequent changes measured on the same fixtures need an independent evaluation before release.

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
