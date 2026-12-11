# Model v1: final evaluation

Owner: Aryan. The declaration is `V1_Experiment.md`, written on 8 December 2026 before any training. The official test was read once, on 11 December 2026 (IST), after selection, calibration and the policy run were frozen. Nothing in this file changed a prediction or a score.

## Decision

**v1 meets the declared ship rule on the full official test: anchored micro F1 is 36.20 percent against the threshold of 33.23 percent, and v1 shows 5,032 false highlights against a limit of 6,377. 5-D6 may ship it.**

The interval for the gain excludes zero (2.02 to 4.02 points), so the gain is not within sampling noise on this test set. The same test set was read once for v0, and the question limit was chosen after that reading, so this result is a second look at the same documents. It does not confirm v1 on fresh data.

v1 finds fewer gold spans than v0. Recall falls from 68.0 to 64.2 percent: v1 misses 947 gold spans where v0 missed 846. Precision rises from 22.0 to 25.2 percent. The rule would have been written up the same way if v1 had failed it.

## What was recomputed

`ml/v1_close/final_analysis.py` recomputes every figure below on the laptop, with no model run. It reads the saved records, rebuilds the gold from the frozen sources and scores with v0's unchanged `match_counts`. It stops on any difference in the checks of the table below, except where the table says otherwise. Its output is `final_analysis.json` in `data/processed/cuad/kaggle_v1_a/` (gitignored).

| Check | Result |
|---|---|
| `phase1_frozen.json`, file SHA-256 | `9605e280...1365d3`, the pin |
| `phase1_report.json`, canonical SHA-256 | `3a170f22...ef73d`, the pin, and equal to the report hash inside the frozen record |
| `phase2_report.json` | `phase1_frozen_sha256` equals the pin; status `official_test_complete`; finished by the 31 December deadline |
| Frozen record against the bundle, config and code | Passes `check_frozen`: bundle manifest `76e6611f...c032`, config hash, and the hash of every file in `ml/scripts`, `ml/clauseanchor_core` and `ml/v1` |
| Run identity of the test | Recomputed from this checkout: `47f82c42...29d3`, as in the report |
| `phase1_records.zip` | 1,558 `dev_cal` and 1,558 `dev_policy` records (3,116), each checked against its task, the run identity and the analyzer contract; record digests equal the freeze |
| `phase2_records.zip` | 4,182 records, same checks; record digest `42297d0f...0d4f` equals the report |
| `dev_policy` measurement | Equal to the report, to the last digit |
| `dev_cal` extraction counts, calibration status and failed check | Equal to the report |
| Calibration floats | Equal to the report within 9.6e-15 relative. See "Calibration" |
| Phase 2 scores, full set and sensitivity set | Equal to the report, to the last digit |
| `selection_score.json` on `dev_select` | 1,599 rows re-matched: tp 619, fp 1,495, fn 316 |
| v0's report | From `evidence/report.json` in the `model-v0` release archive (asset SHA-256 `28d43542...e758`, as in `image.yml`); canonical SHA-256 `83d670a3...cf6d` |

The file hashes in "Artifact identities" for the phase 2 report, the two record archives and the v0 release asset were taken from this run and are not pinned in the script. Everything else in the table is compared in the script, or in the frozen-record check it calls.

The calibration fit runs scipy's optimizer. Kaggle and this laptop (scipy 1.17.0) agree on every integer, string and verdict, and on the floats to within 9.6e-15 relative. The script stops at 1e-9. This is the one place where the recompute is not bit for bit.

## The ship rule

The rule: anchored micro F1 above 3594/10817 (v0's 33.22548 percent) and at most 6,377 false highlights, on the full official test.

| | Exact | Decimal |
|---|---|---|
| v1 anchored micro F1 | 3392/9371 | 36.19678 percent |
| Threshold | 3594/10817 | 33.22548 percent |
| v1 false highlights | 5,032 | limit 6,377 |

Both conditions hold. v1 is 2.97 points above v0 in micro F1 and shows 1,345 fewer false highlights.

## v0 and v1 side by side

Anchored scoring: a candidate matches a gold span one to one at a character overlap of 0.5 or more, counted by v0's `match_counts`. Every number is a review candidate: confidence is null and nothing is accepted.

**Full official test: 102 documents, 99 families, 4,182 questions, 2,643 gold spans.**

| | Candidates | TP | FP | FN | Precision | Recall | Micro F1 | Macro F1 | Exact matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| v0 | 8,174 | 1,797 | 6,377 | 846 | 21.98% | 67.99% | 33.23% | 35.23% | 1,488 (56.30%) |
| v1 | 6,728 | 1,696 | 5,032 | 947 | 25.21% | 64.17% | 36.20% | 37.02% | 1,399 (52.93%) |

**Sensitivity set: 93 documents, 92 families, 3,813 questions, 2,441 gold spans.** It drops the nine documents with a confirmed overlap.

| | Candidates | TP | FP | FN | Precision | Recall | Micro F1 | Macro F1 | Exact matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| v0 | 7,641 | 1,659 | 5,982 | 782 | 21.71% | 67.96% | 32.91% | 34.96% | 1,366 (55.96%) |
| v1 | 6,268 | 1,566 | 4,702 | 875 | 24.98% | 64.15% | 35.96% | 36.77% | 1,287 (52.72%) |

v1's exact-match recall also drops, by 3.4 points on the full set, so v1 places fewer boundaries exactly as well as finding fewer spans.

**Per document, full set** (mean, 95th percentile, maximum):

| | v0 | v1 |
|---|---|---|
| False highlights | 62.52, 198.25, 597 | 49.33, 159.75, 530 |
| Missed gold spans | 8.29, 18.85, 31 | 9.28, 21.95, 38 |
| Returned candidates | 80.14, 219.40, 663 | 65.96, 178.95, 589 |

On the sensitivity set the false highlights per document are 64.32 for v0 and 50.56 for v1; missed gold spans are 8.41 and 9.41.

**Questions with no candidate, full set.** v0 returns nothing for 2,242 questions, 36 of which have gold. v1 returns nothing for 2,380, 38 with gold.

| Full-test stratum | Questions | Gold | v0 TP / FP / FN | v1 TP / FP / FN |
|---|---:|---:|---|---|
| No gold | 2,938 | 0 | 0 / 1,668 / 0 | 0 / 1,289 / 0 |
| One gold | 762 | 762 | 666 / 1,993 / 96 | 661 / 1,555 / 101 |
| Multiple gold | 482 | 1,881 | 1,131 / 2,716 / 750 | 1,035 / 2,188 / 846 |

The strata by processing completeness are in the next section, because the two models split them very differently.

## The interval

The declared bootstrap: 99 families resampled 2,000 times with seed 20261029, the same draw for both models. Each replicate sums tp, fp and fn over the drawn families and takes micro F1. v0's per-family counts come from the `model-v0` release report above. Before the difference was taken, the same draw reproduced v0's own reported precision interval and v1's, to the last digit, which checks the draw.

| | 95% interval, micro F1 | Mean of replicates |
|---|---|---|
| v1 minus v0 | +2.02 to +4.02 points | +2.98 points |
| v1 | 33.00% to 39.46% | |
| v0 | 30.40% to 36.36% | |

v1 is ahead of v0 in all 2,000 replicates. The lower end is above zero, so the docs do not need the "within sampling noise" wording for the micro F1 gain. The interval resamples families of fixed outputs. It leaves out the variation between training runs: each arm was trained once.

Each report also holds a descriptive family bootstrap for its own model, with the same seed and 2,000 replicates. These are the 95 percent intervals on the full test:

| Metric | v1 | v0 |
|---|---|---|
| Precision | 22.29% to 28.33% | 19.62% to 24.77% |
| Recall | 61.74% to 66.41% | 65.58% to 70.33% |
| Exact-match recall | 50.56% to 55.46% | 53.75% to 58.88% |
| False highlights a document | 37.46 to 62.82 | 47.89 to 79.63 |

The separate intervals overlap for precision and for recall. The paired interval above is the one that bears on the ship rule, because it compares the two models on the same draws.

## The 11 categories v0 cut

v0 cut the question at 64 tokens for 11 of the 46 categories. In the test these are 1,122 questions (11 categories, 102 documents). The figures are descriptive and gate nothing. Counts are tp / fp / fn on the full test, with F1 in percent.

| Category | Gold | v0 | v1 | v0 F1 | v1 F1 | Change |
|---|---:|---|---|---:|---:|---:|
| cap on liability | 118 | 93 / 359 / 25 | 89 / 260 / 29 | 32.6 | 38.1 | +5.5 |
| post termination services | 82 | 55 / 469 / 27 | 51 / 348 / 31 | 18.2 | 21.2 | +3.1 |
| exclusivity | 78 | 60 / 195 / 18 | 58 / 201 / 20 | 36.0 | 34.4 | -1.6 |
| rofr rofo rofn | 68 | 44 / 147 / 24 | 35 / 94 / 33 | 34.0 | 35.5 | +1.6 |
| change of control | 62 | 42 / 171 / 20 | 38 / 113 / 24 | 30.5 | 35.7 | +5.1 |
| covenant not to sue | 44 | 30 / 83 / 14 | 26 / 54 / 18 | 38.2 | 41.9 | +3.7 |
| no solicit employees | 18 | 16 / 15 / 2 | 11 / 15 / 7 | 65.3 | 50.0 | -15.3 |
| uncapped liability | 16 | 14 / 121 / 2 | 12 / 65 / 4 | 18.5 | 25.8 | +7.3 |
| unlimited license | 6 | 2 / 5 / 4 | 2 / 2 / 4 | 30.8 | 40.0 | +9.2 |
| source code escrow | 5 | 3 / 3 / 2 | 1 / 1 / 4 | 54.5 | 28.6 | -26.0 |
| most favored nation | 3 | 1 / 12 / 2 | 1 / 8 / 2 | 12.5 | 16.7 | +4.2 |
| All 11 together | 500 | 360 / 1,580 / 140 | 324 / 1,161 / 176 | 29.5 | 32.6 | +3.1 |

F1 rises in 8 of the 11 categories and falls in 3. Recall falls in 9 and stays level in 2. The three smallest categories (3, 5 and 6 gold spans) move by one or two spans, so their changes mean little. The 11 categories together lose 36 true positives and 419 false highlights.

Across all 41 measured categories, macro F1 rises from 35.23 to 37.02 percent on the full test and from 34.96 to 36.77 percent on the sensitivity set.

## dev_select, dev_policy and the test in one place

`dev_select` picked the epoch of arm A and decided that arm A was eligible, so its figures are not an independent estimate. `dev_policy` and the test took no part in any choice. v0's `dev_select` and test figures come from `ml/configs/cuad_v1_experiment.json` and its report; v0's `dev_policy` figures come from `CUAD_CandidatePolicy.md`.

| Partition | Documents | Model | Candidates | TP | FP | FN | Precision | Recall | Micro F1 |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| `dev_select` | 39 | v0 | 2,522 | 648 | 1,874 | 287 | 25.69% | 69.30% | 37.49% |
| `dev_select` | 39 | v1 | 2,114 | 619 | 1,495 | 316 | 29.28% | 66.20% | 40.60% |
| `dev_policy` | 38 | v0 | 3,128 | 680 | 2,448 | 311 | 21.74% | 68.62% | 33.02% |
| `dev_policy` | 38 | v1 | 2,623 | 649 | 1,974 | 342 | 24.74% | 65.49% | 35.92% |
| Official test | 102 | v0 | 8,174 | 1,797 | 6,377 | 846 | 21.98% | 67.99% | 33.23% |
| Official test | 102 | v1 | 6,728 | 1,696 | 5,032 | 947 | 25.21% | 64.17% | 36.20% |

The pattern repeats on all three: fewer candidates, higher precision, lower recall, higher F1. v1's gain in F1 is 3.1 points on `dev_select`, 2.9 on `dev_policy` and 3.0 on the test, so the test result does not look like a lucky draw against the two development sets.

v1's training run: arm A, Tesla T4, 3,471 optimizer steps, best checkpoint `checkpoint-000020` (epoch 3), 1.44 session hours (`run_summary.json`). Arm B never trained because it failed the 5-D3 CPU gate (1.786 against 1.5, recorded in `BuildLog.md`, part 5-D3), so the "best arm" choice reduces to whether arm A was eligible. Arm A was: its run finished, it passed the CPU gate on the trained bundle (ratio 1.031 at 8 threads, 0.551 at 2 threads, v0 timed in the same session), and it shows 1,495 false highlights on `dev_select` against the limit of 2,061.

## Calibration and policy

**Calibration on `dev_cal`** (38 documents, 1,558 questions), v0's method and gate unchanged. Status `unvalidated`. The failed check is `nonempty_bin_gaps`, the same check v0 failed. The declaration holds v1 confidence at null whatever calibration shows, and it stays null. The calibration deadline (22 December 2026) was met.

**Operating policy on `dev_policy`** (38 documents, 1,558 questions): v0's candidate-only policy, with review candidates, null confidence, no accepted findings and no absence decisions. The decision is `retain_candidate_only`. v1 returns 2,623 candidates: tp 649, fp 1,974, fn 342. v0 returned 3,128: tp 680, fp 2,448, fn 311. The policy deadline (23 December 2026) was met.

## Questions that did not finish processing

| | v0 | v1 |
|---|---:|---:|
| Full test | 1,176 | 70 |
| Sensitivity set | 1,074 | 65 |

The cause follows from the saved records and the code:

- v0's analyzer (`ml/clauseanchor_core/analyzer.py`, line 163) adds the issue `question_truncated_first64` to every question longer than 64 tokens, and a question with an issue is processing-incomplete. In v0's report, 1,122 questions carry it. That is every question of the 11 cut categories (11 categories, 102 documents).
- v1's analyzer (`analyzer_v1.py`) has no such issue, because the 128-token limit exceeds the longest catalogue question (106 tokens). The only issue it can raise is `boundary_review`, for a candidate that touches the edge of a window. All 70 of v1's incomplete questions carry only that issue.
- v0's 1,176 is 1,122 truncated questions plus 68 with a boundary flag, less the 14 that have both. The sensitivity set works the same way for v0: 1,023 truncated plus 64 flagged, less 13 with both, gives 1,074. v1's 70 and 65 are boundary flags alone.
- Boundary flags do not stay the same between the models: v0 flags 68 questions, v1 flags 70, and 30 are flagged in both. Both the weights and, for the 11 cut categories, the window layout differ, so the two sets differ. This was not split further.

The number is a count of flags, not a measure of accuracy. In v0's full-test report the 1,176 incomplete questions held 678 gold spans, 500 of them in questions that the 64-token cut truncated. In v1 the 70 hold 196 gold spans and the 4,112 complete questions hold 2,447.

| | v0 complete | v0 incomplete | v1 complete | v1 incomplete |
|---|---:|---:|---:|---:|
| Questions | 3,006 | 1,176 | 4,112 | 70 |
| Gold | 1,965 | 678 | 2,447 | 196 |
| TP / FP / FN | 1,348 / 4,395 / 617 | 449 / 1,982 / 229 | 1,590 / 4,578 / 857 | 106 / 454 / 90 |

## Limitations

These are the limitations of the phase 2 report, plus the ones the declaration names.

- The same text was read once for v0. This result is a second look at the same set, not a fresh confirmation. The longer question limit was chosen after v0's test reading showed 1,122 cut questions.
- Confidence is null and nothing is accepted. These numbers describe review candidates, not accepted findings. v1 produces no absence decision.
- Per-category figures are descriptive and gate nothing.
- Each arm was trained once, and v0 trained on another GPU with its own microbatch. A gap between v1 and v0 cannot be put down to the question limit alone. The interval does not include the variation between training runs.
- `dev_select` picked the epoch. The test figures took no part in any choice.
- v1 has no official AUPR: the authors' reference path was not run, as declared. The figures above score the app's analyzer only.
- On the gate's document v1 takes 3 percent longer than v0 at the default 8 threads (ratio 1.031; 38.2 and 37.0 seconds). At 2 threads the ratio is 0.551 (45.2 and 82.0 seconds). The gate gates the first ratio, and the second is recorded only. I did not look into why v0 slows down more than v1 at 2 threads. 5-D6 times the real backend.
- Calibration floats recompute to 9.6e-15 relative, not bit for bit.

## Artifact identities

| Artifact | SHA-256 |
|---|---|
| `clauseanchor_candidate_v1_a.zip` (file) | `5c5f4f6e77ac1125536eaa8cde1688c650b03112b4d77ae6551d4e2fbbdf46c0` |
| Bundle manifest (canonical JSON) | `76e6611fcb9b6c3b35fed67c59c0354dfcaaee5d9137eb81c871ec3fbf82c032` |
| `selection_score.json` (file) | `b0b37389826072da56db3a278e2904af28b672ca76f478fbc1267ec88c365a30` |
| `phase1_frozen.json` (file) | `9605e2808072ad0ce3c70c0fde363699eb86fd055373e85947747fdc2d1365d3` |
| `phase1_report.json` (canonical JSON) | `3a170f22e6585209499c984eee7d97071aea8126860dcd76e9a5539586cef73d` |
| `phase2_report.json` (canonical JSON) | `6093a1b4fe2b98d5680b2f3ba6018c1a1a8c1b0339955241f01c8614cda5515f` |
| `phase1_records.zip` (file) | `0a63f228b93454943bdd7fa4ca8b3ec3a0d22d78bfe683cd28beb70d668b59f3` |
| `phase2_records.zip` (file) | `c1fe13bc5720ce36cf5ea183c293a83e3b560c8fb75cb95dfdf17fd21775d077` |
| v0 final report (canonical JSON) | `83d670a3f90b41a5ba289112ee2465620a7617ba774689af0519ef95ed11cf6d` |
| v0 release asset (file) | `28d43542251d8b1800b2904f3c70e03840487188971ac0bf8bde8b3b93cbe758` |

Both Kaggle phases ran at commit `419c1374a19ca63ab3a97514b1e2bccf27336dca` on a Tesla T4: phase 1 in 0.52 session hours, phase 2 in 0.59.

## Reproduction

Keep `data/processed/cuad/kaggle_v1_a/` outside Git. Do not run the model on the test again. With the CPU venv (`C:\dev\venvs\clauseanchor-ml`, scipy 1.17.0) and the `model-v0` release archive on disk:

```powershell
C:\dev\venvs\clauseanchor-ml\Scripts\python.exe ml\v1_close\final_analysis.py --run-dir data\processed\cuad\kaggle_v1_a --v0-zip <path to clauseanchor-candidate-prototype-v0.zip> --scratch <an empty folder>
```

The script unpacks the trained bundle into `--scratch`, reads the saved records and runs no model. It took 42 seconds on this laptop. Run one copy at a time for a given `--scratch` folder and output file.
