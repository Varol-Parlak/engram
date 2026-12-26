# Engram release plan

Keep project filing under manual review until the release checks pass. The [benchmark report](docs/memory-results.md) records the starting measurements. The [implementation plan](docs/engram-implementation-plan.md) and [memory redesign](docs/engram-memory-redesign.md) describe the intended behavior.

## 1. Fix classification before expanding automation

- [ ] Fix project selection. All 30 standalone memories were incorrectly assigned to projects. Test unfiled notes alongside similarly named projects and implicit references. Require at least 95% correct assignments and report coverage and standalone errors separately.
- [ ] Reduce the 26 extra proposals. Measure usefulness with human review and aim for at least 90% precision and recall. The initial 86.7% precision and 100% recall measured evidence matches only.
- [ ] Improve kind and exact lifecycle accuracy from 152/170 (89.4%) to at least 90%. Score likely completion separately. Check for false commitments, especially tentative decisions.
- [ ] Recover the original fixture's 22/27 kind-and-evidence matches from the current 17/27. Inspect each loss and repeat the bilingual Ask checks. Reserve fresh source families for evaluation after tuning.

## 2. Verify performance and recovery

- [ ] Compare classification and Ask on the same machine under matched load. Investigate the increase in median classification time from 1.15 to 3.99 seconds and median Ask time from 1.95 to 3.10 seconds. Record p95, queue delay, missed items and reviews per 100 notes.
- [ ] Test real Ollama outages in a disposable environment before capture, during inference and before writes. Restart Engram and recover once per job. Repeat with only Nomic unavailable. Verify a malformed input cannot stall the queue.
- [ ] Install and restore on a clean Windows machine. Check old backups, exclusions, AI pause, rescan interruption, rollback, tray launch and browser fallback.

## 3. Validate automatic actions and run the local trial

- [ ] Test creation, updates, closure, reopening, evidence attachment and decision replacement independently with fresh existing targets, contradictory evidence and locked fields. Require at least 98% correct joint actions, targets, states and source roles. Report sample sizes and uncertainty by language and operation.
- [ ] Keep automatic actions off by default. Require explicit opt-in and at least 100 active reviews with at most two errors per eligible category. Block the affected action on any privacy leak, false commitment, false closure or reopening, duplicate write or protected-field overwrite.
- [ ] Run **Review → Local trial** for seven days before broad release. Audit a sample of skipped, accepted and rejected material. Track incorrect automatic changes, misses, redundant reviews, queue delay and median review time, aiming for under 15 seconds per review.
- [ ] Keep trial content local. Publish aggregate results and remaining limitations. Require at least 90% complete supported answers and 95% correct abstentions on fresh Ask cases with manually verified citations. Reassess each release gate before enabling broader use.
