# ML build log

## 2026-09-26: starter preparation

- Reviewed repository commit `58878355abe7367bf80d383a30acf6472ac8bd3d`.
- Prepared a standalone Phase 1 bundle. No remote GitHub changes were made.
- Added framework-independent core types, strict JSON conversion, generated schema, exact-text fixture, fixture-bound analyzer, check script and 26 unit tests.
- Verified on Python 3.12.14 on Linux: checker passed and all 26 tests passed.
- Windows installation and Colab execution remain user verification steps. No dataset download, GPU training, model accuracy evaluation or legal rule review has been performed by the starter.
- Next action: install into the current clone without overwriting existing files, run local checks, record local Python/OS and commit hash, then agree the app adapter with Aryan.

## New entry template

```text
Date:
Goal:
Starting commit:
Environment:
Commands:
Observed result:
Data/model/config revisions and hashes:
Failure or limitation:
Exact next action:
```
## 2026-10-01: Local starter verification

- Editor: VS Code on Windows.
- Environment: Conda environment named clauseanchor.
- Python version: 3.12.14.
- Package: clauseanchor-core 0.1.0, installed in editable mode.
- Sample analyzer: PASS for contract version 2.0.
- Tests: 26 tests passed.
- Real model training: not started.
- Application integration: pending.
- Next action: review and commit the ML starter files.

## 2026-11-30: Part 5-A3, the suite on a fresh clone

- Owner: Aryan, from 29 November 2026, when Tanishq Arya handed over `ml/` and `docs/ml/`.
- Goal: `python -m unittest discover -s ml/tests` and `pytest ml/tests` end with 0 failures and 0 errors on a fresh clone. Brief: `.handoff/5-A_test_hardening_prompt.md`, part 5-A3.
- Starting commit: `bef1174`.
- Environment: WSL2 Ubuntu 24.04, Python 3.12.3, as root, in copies of the tree under `/root/ca`. One venv: `torch==2.9.1+cpu` from the CPU index, then `ml/requirements-baseline.txt` and `pytest==9.1.1`. Each copy had `pip install --no-deps -e ./ml` before its run. No copy had `models/` or `data/external/`.
- Commands: `python -m unittest discover -s ml/tests`, then `python -m pytest ml/tests -p no:cacheprovider -q -rfEs`.

Observed result:

| Copy | `unittest` | pytest |
|---|---|---|
| HEAD, from `git archive` | 556 run: 1 failure, 29 errors, 2 skipped | 529 passed, 27 failed, 46 errors, 19 skipped |
| HEAD plus this part's diff | 600 run: 0 failures, 0 errors, 72 skipped | 530 passed, 0 failed, 0 errors, 89 skipped |
| The same, with both folders present but empty | 556 run: 0 failures, 29 errors, 2 skipped | 530 passed, 26 failed, 44 errors, 19 skipped |

`unittest` counts a class whose `setUpClass` errors or skips once, and runs none of its tests. That is why HEAD ran 556 and the fixed copy 600: 44 tests in three classes now report one by one. pytest counts every test.

The last row shows the skips lift. With the folders present but empty, every skipped test runs again and fails as it does on HEAD. So a machine with the assets runs these tests as before. No assertion changed, apart from the one line below that Aryan approved.

What changed in `ml/tests/`:

- `test_bundle(root)` in `test_candidate_analyzer.py` is now `write_bundle(root)`. pytest had collected it as a test twice, once through the import in `test_candidate_api.py`, and failed both for lack of a `root` fixture.
- `needs_tokenizer` in `test_candidate_analyzer.py` skips when `models/cuad_clean_backbone/roberta-base/` is missing. It covers `CandidateAnalyzerTests`, `ExporterTests`, one `FrozenParityTests` test and, by import, `ActualAppTests` in `test_candidate_api.py`. `test_candidate_release.py` checks the same folder in its own decorator, so torch still loads only inside that test.
- `needs_reference` in `test_cuad_final_evaluation.py` skips `RecordAndMetricTests`, `RunnerTests`, `VerificationTests` and `RealReferenceEngineTests` when `data/external/cuad_baseline/` is missing.
- The two skips that already existed, in `test_cuad_features.py` and `test_cuad_training_plan.py`, now name `models/cuad_clean_backbone/roberta-base/tokenizer.json` in their reasons.
- `test_backend_pin_ignores_only_windows_line_endings` in `test_candidate_api.py` no longer compares the live `backend/app` with `BACKEND_PIN`. That comparison was HEAD's one failure, and it had nothing to do with assets. The pin is the backend reviewed at `49c2c17` on 31 October. Fourteen commits have changed those files since, so the test failed on every machine. `smoke_candidate_api.preflight()` still makes the same check before every real smoke run. The test keeps its check that only CRLF line endings are ignored. Aryan chose this on 30 November.

Skips on a fresh clone, counted per test as pytest reports them:

| Tests | Missing path | Reason ends with |
|---|---|---|
| 43: 29 in `test_candidate_analyzer.py`, 13 in `test_candidate_api.py`, 1 in `test_candidate_release.py` | `models/cuad_clean_backbone/roberta-base/` | run `ml/scripts/prepare_cuad_training_assets.py` |
| 27 in `test_cuad_final_evaluation.py` | `data/external/cuad_baseline/` | run `ml/scripts/prepare_cuad_baseline.py` |
| 19: 9 in `test_cuad_features.py`, 10 in `test_cuad_training_plan.py` | `models/cuad_clean_backbone/roberta-base/tokenizer.json`, or `transformers` | run `ml/scripts/prepare_cuad_training_assets.py` in the pinned environment |

`unittest` reports 72: the first two rows (70), plus 2 for the classes in the last row, which skip in `setUpClass`.

- Failure or limitation: on Windows the suite does not run clean on this laptop. The system Python 3.12 has unpinned packages (scipy 1.18.0, torch 2.12.1) and no `transformers`, and nothing was installed for this part. HEAD gave 543 run, 3 failures, 61 errors and 2 skipped. With this part, 552 run, 3 failures, 41 errors and 30 skipped. The 41 errors are the scripts' own `scipy==1.17.0` pin check (33) and the missing `transformers` (8, two of them whole modules). The 3 failures are tests that expect another message and get the scipy one. pytest stops at collection on the two modules that import `transformers`. The scipy check fires before scikit-learn loads, so the Application Control block on scikit-learn never came up. The 20 HEAD errors in tests that need the two folders became skips.
- Not run: the gated tests with the real assets. That needs the two prepare scripts, about 950 MB of downloads.
- Exact next action: 5-A4 runs this suite in CI on `ubuntu-24.04`, with the same installs.