# Memory release scorecard · 24 December 2026

**Keep automatic project filing off.** On disposable libraries, the classifier assigned every standalone memory to a project and generated 26 extra proposals. On the original fixture, it promoted one tentative statement and found fewer correct kinds than the baseline. These results fall short of the [release checks](engram-implementation-plan.md). No personal library was upgraded, analyzed or enrolled in a trial for this evaluation.

## Same-fixture comparison

The [regression results](benchmarks/regression.json) cover the original 25 notes with 27 labels, 20 search queries and the bilingual question set. Both classifiers used local Qwen3.5 9B. The starting revision was `a712240`. The new run uses `memory-v5`. Counts for filing include every proposed assignment.

| Measure | Starting revision | New build |
| --- | ---: | ---: |
| Proposals per 100 notes | 152 | 152 |
| Correct kind and evidence | 22/27 | 17/27 |
| Missed labels | 5/27 | 10/27 |
| Correct project | 15/19 | 21/33 |
| Correct kind and project | 10/19 | 14/33 |
| Tentative statements promoted | 0 | 1 |
| Median classification time | 1.150 s | 3.987 s |
| 95th percentile classification time | unrecorded | 5.566 s |
| Top-three keyword / concept hits | 10/20 and 20/20 | 10/20 and 20/20 |
| Complete supported answers | 7/7 | 7/7 |
| Supported claims with valid quotes | 8/8 | 8/8 |
| Correct abstentions | 2/2 | 2/2 |
| Median / 95th percentile live Ask time | 1.949 / 3.103 s | 3.099 / 11.329 s |

The rules reference found 12/27 labels, with 12/17 correct projects and 4/17 correct joint matches. Rules remain available to the benchmark. The current classifier measurement includes disposable SQLite setup and ran with other local work in progress. The timings describe these runs only. A paired test under controlled load is still needed.

Ask used Nomic embeddings. Both runs indexed 122/122 inputs. The new run completed 4/4 answerable English cases and 3/3 Turkish cases, with one correct abstention in each language. The samples are small. Even 7/7 has a 95% Wilson lower bound of 65%. Seven additional live development checks passed for proposal-only abstention, speaker attribution, adoption, replacement, forgetting, and a cited 42 − 34 comparison in English and Turkish. These checks use known answers and seeded memory events. They do not measure end-to-end classification quality.

## Development comparison

All four stages used the same 12 cases, 12 labeled claims and 11 intended assignments. The context prototype also changed the output schema and instructions, so the first difference cannot be attributed to context alone. Later stages added project descriptions and then correction examples. The production classifier uses a separate constrained schema.

| Stage | Matched anchors / proposed | Correct kind and state / matched | Correctly routed / routable | Median / p95 in seconds |
| --- | ---: | ---: | ---: | ---: |
| [Original](benchmarks/baseline.json) | 8/8 | 5/8 | 1/11 | 0.837 / 1.054 |
| [Context](benchmarks/context.json) | 11/11 | 3/11 | 4/11 | 1.723 / 3.926 |
| [Project profiles](benchmarks/projects.json) | 11/12 | 3/11 | 8/11 | 1.976 / 6.396 |
| [Corrections](benchmarks/corrections.json) | 11/12 | 3/11 | 9/11 | 2.483 / 8.506 |

* All four stages missed “Cedar won’t start.” Context recovered “Check if sync is enabled” as an open task. Profiles assigned it to Cedar.
* Clear agreement already produced a decision. Profiles supplied its missing project. The ambiguous reply with two options stayed empty throughout. Branch isolation is tested separately in the library.
* The original found one decision in the SQLite sentence. Context separated the migration and rollback tasks, but labeled both suggested and called the decision a fact. Profiles and examples left those errors in place.
* Profiles recovered the Turkish tile task and the mixed podcast task. They also introduced a spurious instruction for “Sağ ol, tekrar dene.” The Turkish subtitle correction recovered Poyraz, while the mixed subtitle example stayed unassigned.

## Frozen classifier evaluation

The [production report](benchmarks/production.json) records the model digest, settings, prompt version, dataset hash, language counts and 95% Wilson intervals. Runs used Qwen3.5 9B at temperature zero, thinking off, context 16,384 and batch size 128. Five new project families use parallel templates with similar project names. There are 45 empty cases. Development families are separate. An earlier prototype exposed one discarded family during debugging. That family is excluded, but template patterns were familiar. Repetition limits independence and makes the intervals optimistic.

| Language | Notes | Matched / proposed | Matched / labeled | Correct kind and state / matched | Correct project / assigned | Standalone misfiled | Exact / labeled | Median / p95 in seconds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| English | 100 | 80/91 | 80/80 | 67/80 | 65/91 | 15/15 | 23/80 | 1.746 / 4.045 |
| Turkish | 100 | 80/95 | 80/80 | 75/80 | 65/95 | 15/15 | 40/80 | 1.758 / 4.510 |
| Mixed | 15 | 10/10 | 10/10 | 10/10 | 10/10 | — | 10/10 | 1.947 / 2.584 |
| Total | 215 | 170/196 | 170/170 | 152/170 | 140/196 | 30/30 | 73/170 | 1.748 / 4.243 |

A match consumes one labeled text anchor found in a verbatim quote. This gives 86.7% precision (81.3–90.8%) and 100% recall (97.8–100%) for anchors. A long quote can contain the right words while the interpretation is wrong. Human usefulness remains unmeasured. Kind and exact state reached 89.4% (83.9–93.2%). Project coverage was 140/140. Assignment precision was 71.4% (64.7–77.3%) including extras.

Exact matches also require the expected action, speaker, project, target, relation and uncertainty. All positive labels in this set expect creation. Of 114 proposed creates, 73 were exact (64.0%, 54.9–72.3%). The 82 review recommendations cannot match a create label. Deferring a proposal is safe when evidence is weak. All 196 suggestions went to review, or 91.2 per 100 notes, and zero were applied automatically. This set gives no estimate of automatic update, closure, reopening, likely completion, linking or replacement accuracy. Those operations need independent examples with existing targets and conflicting evidence.

## Verification and rollout

Windows CPython 3.12.7 passed 261 unit tests, seven desktop smoke checks and a disposable PyInstaller executable smoke check. Separate live bilingual model and Ask checks passed. Outage tests injected generation and embedding failures independently. Stopping the user's Ollama service and clean-machine recovery remain untested. The desktop checks include a 64-source historical preview, pause, resume and cancellation.

Automatic actions default to off. An eligible category requires explicit opt-in and at least 100 active human reviews with at most two wrong. New project assignments and ordinary new commitments stay in review. Simple automatic creation is limited to unfiled ideas, notes and problems. Scoped replacements have separate controls. Model links can target existing items. For two new items from one batch, save both before adding a link manually.

Before broader release, collect a seven-day local trial from **Review → Local trial**. Inspect sampled skips, time reviews, check queue delays, audit incorrect changes and compare redundant reviews and misses against the same workload. The trial has not started. Keep raw evidence local. Run `python -m engram.trial PATH_TO_ENGRAM_SQLITE` for a local report. Re-evaluate with fresh independent families and manually checked answers before expanding automation.

## Reproduction

Run the following in the activated Windows environment with local Qwen and Nomic models. Use separate output folders for each run. The memory benchmark writes a synthetic per-case audit and summary for each stage. Only aggregate results and synthetic question identifiers are retained here.

```powershell
python -m engram.benchmark
python -m engram.benchmark --live
python -m engram.benchmark --current
python -m tests.memory_benchmark --out "$env:TEMP\engram-dev"
python -m tests.memory_benchmark --eval --out "$env:TEMP\engram-eval"
python -m tests.rag_benchmark --live --json
python -m tests.connected_benchmark
python -m tests.live_ai_smoke
python -m tests.ask_smoke --live
.\build.ps1
```
