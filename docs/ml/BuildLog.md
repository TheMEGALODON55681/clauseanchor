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

## 2026-12-07: Part 5-D1, map the pipeline and pin the training packages

- Goal: tidy the ML track before model v1 without touching v0's evidence. Brief: `.handoff/5-D_model_v1_prompt.md`, part 5-D1.
- Starting commit: `76dc60f`.
- Environment: WSL2 Ubuntu 24.04, Python 3.12.3, as root. The tests ran in a fresh copy of the working tree under `/root/ca`, with the 5-A venv (`torch==2.9.1+cpu`, `ml/requirements-baseline.txt`, `pytest==9.1.1`). A second venv, made for this part, resolved the training pins.
- Commands: `python -m unittest discover -s ml/tests`, `python -m pytest ml/tests -p no:cacheprovider -q`, `python -m pyflakes ml/tests`, `python -m pip check`.

What changed:

- `Pipeline.md` is new. It lists every step from the CUAD source to an exported bundle, read from the code, and what v1 cannot reuse.
- No script was removed. The decoder validation identity records a digest of each file in `ml/scripts/`. No top-level name in the ML code goes unused. Five unused imports stay in four scripts for the same reason.
- 19 unused imports came out of 13 files in `ml/tests/`. No test or assertion changed.
- `ml/requirements-data.in` is pinned: `huggingface_hub==0.36.2`, `PyYAML==6.0.3`.
- `ml/requirements-train.txt` is new: `torch==2.9.1+cu126`, `transformers==4.57.6`, `tokenizers==0.22.2`, `safetensors==0.7.0`, `numpy==2.3.5`, `scipy==1.17.0`, `sentencepiece==0.2.3`, `protobuf==7.36.2`. The cu126 build is for Kaggle's P100: the cu128 build has no kernels for it. torch installs first, from the PyTorch index; the file has no extra index.
- `README_ML.md` no longer offers an Intel Mac: torch 2.9.1 has no build for it (finding 5 of the 5-A review).

Read from the model repository on 7 December 2026: `microsoft/deberta-v3-base` is at `8ccc9b6f36199bec6961081d44eb72fb3f7353f3` and publishes `pytorch_model.bin`, with no safetensors file. Its fast tokenizer adds 3 special tokens to a pair. 8 of the 46 questions are over 64 tokens, the longest is 102 and none is over 128.

Results:

| Check | Result |
|---|---|
| `unittest`, Linux | 600 run, 72 skipped, 0 failures |
| `pytest`, Linux | 530 passed, 89 skipped, 197 subtests (as in 5-A3) |
| `pyflakes ml/tests` | No undefined name, no unused import |
| `pip check` on the training pins | Clean |

- Review of the diff: it led to the two-step torch install, and in `Pipeline.md` to the full manifest path, the scope of the `check-ignore` rule, the local package install, the step 3 defaults, the source of the DeBERTa facts and what the script digests bind. The suite ran again afterwards on a new copy, with the same counts, and the training pins resolve without the extra index.
- Left for Aryan: nothing refers to `ml/requirements.txt` (three comment lines) or `ml/notebooks/00_environment_check.ipynb`. Neither was deleted.
- Limitations: the cu126 build was not installed. A CPU build of torch 2.9.1 stood in for it, and the index lists `2.9.1+cu126`. Kaggle's Python version is not checked yet, and the scripts need 3.12. No data or training step ran. The ML suite did not run on Windows.
- Exact next action: 5-D2 declares the v1 experiment before any training.

## 2026-12-08: Part 5-D2, declare model v1

- Goal: write down the v1 experiment before any training. Brief: `.handoff/5-D_model_v1_prompt.md`, part 5-D2.
- Starting commit: `d05f641`, the 5-D1 commit.

Removed after 5-D1: Aryan deleted `ml/requirements.txt` and `ml/notebooks/00_environment_check.ipynb` in `d05f641`, the commit that carries 5-D1, so the "Neither was deleted" line above held only until then. `requirements.txt` held three comment lines. The notebook was the Phase 1 Colab check of the core package. Nothing in the repository referred to either file.

What changed:

- `V1_Experiment.md` and `ml/configs/cuad_v1_experiment.json` are new. They declare the two arms, the CPU gate, the selection and ship rules, calibration, the deadlines, the new core files and how arm B loads DeBERTa's pickle weights.
- `ml/tests/test_v1_experiment.py` is new. Without any model file it fails when a catalogue question is added or changed, or when a file the declaration points at changes. With the tokenizers on disk it counts the tokens again.
- Nothing was trained, and no v0 file, core file or script changed.

Decided in the plan review, where the brief left a gap or asked for more than v1 needs: v1 confidence stays null whatever calibration says; the test is scored only on the app's analyzer; the CPU gate runs before and after training on a fixed `dev_select` document; an arm must be eligible before its score counts; the ship rule uses exact counts and reports a paired family interval; every 5-D5 model run happens on Kaggle.

Environment and commands: WSL2 Ubuntu 24.04, Python 3.12.3, as root, in copies under `/root/ca`. To count windows, the unchanged v0 scripts rebuilt the frozen splits in one copy (`download_cuad_official.py`, `audit_cuad_categories.py`, the two reviews, the family check, `prepare_cuad_pool.py`, `propose_cuad_splits.py`, `freeze_cuad_splits.py`). Aryan approved the two downloads: the authors' `data.zip` (18,309,308 bytes) and `category_descriptions.csv` (8,987 bytes). The v0 window counts for `dev_select`, `dev_cal` and `dev_policy` came out as v0 recorded them: 45,748, 68,405 and 54,622.

Data and config revisions: `FacebookAI/roberta-base` at `e2da8e2f811d1448a5b465c236feacd80ffbac7b`, `microsoft/deberta-v3-base` at `8ccc9b6f36199bec6961081d44eb72fb3f7353f3`, CUAD authors' repository at `67faa0e6023b04fcaae6cc09497ab00e5d63a2a2`. v0's final report in the release archive on the laptop has the canonical SHA-256 that `CUAD_FinalEvaluation.md` records.

Results:

| Check | Result |
|---|---|
| `unittest`, Linux, fresh copy | 604 run, 74 skipped, 0 failures |
| `pytest`, Linux | 532 passed, 91 skipped |
| The new tests with both tokenizers on disk | 4 passed. With one word of one question changed, 2 failed |
| v0 bundle against the core in the working tree | Verified |

- Reviews of the diff: the five-seat review added the named scorer, what the test freeze holds, v0 timed in the same session, the 2-thread timing and arm B's GPU smoke. A second reviewer led to the fixed rule for which pickle keys load and to the 5-D3 test of the v1 question path. The suite ran again afterwards on a new copy, with the same counts.
- Limitations: no arm has run. DeBERTa's CPU time, its encoder tensor names, its behaviour in FP16 and Kaggle's Python version are all unchecked. The ML suite did not run on Windows; the new test file did.
- Exact next action: 5-D3 rebuilds the inputs, smokes both arms and runs the first CPU check.