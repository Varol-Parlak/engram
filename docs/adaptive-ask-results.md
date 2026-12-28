# Adaptive Ask evaluation

On the synthetic bilingual benchmark, live recall@10 changed from 18/22 to 22/22 facts. Fully grounded answers changed from 12/17 to 14/17. Mean live latency changed from 3.78 to 6.66 seconds. Planning and generation account for most of the added time.

## Same corpus, three configurations

Each run imported 137 invented messages from nine conversations into a temporary library. The live subset contained 17 answerable and three unanswerable questions. Each run built the same 142 original chunks with `nomic-embed-text:latest` and used `qwen3.5:9b` on localhost. The final run exercised the code at Commit 8 with a partial backfill. It considered 20 messages in short threads and generated 14 descriptions. Initial turns are ineligible.

| Measure | Baseline fce1515 | Adaptive 6433ed6 | With context 2888d74 |
|---|---:|---:|---:|
| Expected facts at rank ≤ 1 / 22 | 13 | 10 | 10 |
| Expected facts at rank ≤ 3 / 22 | 17 | 19 | 19 |
| Expected facts at rank ≤ 10 / 22 | 18 | 22 | 22 |
| Mean reciprocal rank | 0.829 | 0.732 | 0.732 |
| Facts missing from model input | 3 | 0 | 0 |
| Complete grounded answers / 17 | 12 | 13 | 14 |
| Cited facts matching expected answers / 22 | 16 | 19 | 20 |
| Claims without expected support / all claims | 0/16 | 1/19 | 0/19 |
| Verbatim quotes / citations | 16/16 | 20/20 | 21/21 |
| Abstentions / 3 | 3 | 3 | 3 |
| Failed answer calls | 0 | 0 | 0 |
| Planning and refinement (s) | 0.971 | 2.481 | 2.514 |
| Embedding and vector lookup (s) | 0.378 | 0.324 | 0.392 |
| Lexical lookup and selection (s) | 0.202 | 0.141 | 0.150 |
| Answering (s) | 1.702 | 2.728 | 2.659 |
| Verification (s) | 0.520 | 1.211 | 0.935 |
| End to end (s) | 3.777 | 6.891 | 6.655 |

Times are per-question means. Stage times exclude some orchestration and SQLite setup. Index creation and backfill are outside question latency. The first baseline case included model warm-up. These are individual runs on one machine. Model outputs and tie ordering can vary, so the difference between the two adaptive columns cannot be attributed solely to contextual indexing.

The offline run uses no model or sidecar and includes 25 questions. Recall@10 was 19/26 at baseline and 21/26 in both adaptive runs. In the baseline run, the original short passion question missed both records offline, while the longer paraphrase found one. Live rank measures the selected passage before packing. A grounded answer requires every expected fact, matching revision, answer value and verbatim citation in the packed text. The pattern case also requires qualified wording and independent citations. The scoring contract changed after baseline to account for multi-citation patterns and to accept Turkish equivalents for the unseen activity. Neither case was complete at baseline. A mismatch may reflect wording or missing coverage. An exact quote alone does not establish a correct conclusion.

## Case checks

- **passion** reached packed rank(s) 1, 2. The answer did not meet all scoring criteria.
- **pursue** reached packed rank(s) 3, 8. The answer did not meet all scoring criteria.
- **unseen-turkish** reached packed rank(s) 1. The answer met all scoring criteria.
- **reference** reached packed rank(s) 1, 2. The answer met all scoring criteria.
- **conflict** reached packed rank(s) 3, 1. The answer did not meet all scoring criteria.

The planner uses no topic-specific rules for these questions. The two interest questions share the same expected original messages. The model sometimes lists facts or cites only the explicit preference instead of producing a qualified pattern. Conflicting accounts may yield only one version. The verifier can miss competing text when long records must be clipped. Check the citations before relying on a conclusion.

The first scheduler benchmark produced 13/17 grounded answers, one failed generation and two correct abstentions. Weak contextual matches affected an unseen activity and an ambiguous choice. Both passed targeted replays after raising the contextual similarity threshold and limiting verifier output. The table uses the subsequent full run on the committed code. The middle column records the full adaptive benchmark before the final Turkish prompt adjustment. The targeted replay then recovered the unseen activity case.

## Verification

- `python -m unittest discover` passed 386 tests, including branch isolation, copied turns, contributor changes, hidden history, scoped literal search, mid-call cancellation and queue restart.
- `python -m tests.rag_benchmark --json` and `python -m tests.rag_benchmark --live --json` produce the rankings, claim checks and timings. The JSON reports stayed outside Git.
- `python -m tests.browser_smoke` passed the citation checks, including opening both links on a mocked inference and highlighting the exact quotes.
- **Separate browser failure** — the existing multi-line Windows selection check failed at the assertion comparing the stored exclusion span to the expected CRLF offsets. The same assertion failed on an isolated archive of the original commit `c62d8f1`. The browser suite remains red.
- `python -m tests.packaged_smoke` passed on a fresh temporary PyInstaller build. The installed desktop app was untouched.
