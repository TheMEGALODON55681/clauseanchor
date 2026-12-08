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

## 2026-12-08: Part 5-D3, rebuild the inputs, smoke both arms, first CPU gate

- Goal: rebuild the ignored inputs, write the v1 code, run both arms for 10 updates and run the first CPU gate. Brief: `.handoff/5-D_model_v1_prompt.md`, part 5-D3. Declaration: `V1_Experiment.md`.
- Starting commit: `035705c`, the 5-D2 commit.
- Environment: WSL2 Ubuntu 24.04, Python 3.12.3, as root, in a copy of the tree under `/root/ca/ml-5d3`. Training venv: `torch==2.9.1+cu126` on the laptop's RTX 3050 (6 GB). Tests and the CPU gate: the 5-A venv with `torch==2.9.1+cpu`.

**Result: arm A passes the CPU gate and goes to training. Arm B fails it and is not trained.**

Rebuilt inputs. The unchanged v0 scripts rebuilt the frozen splits from `data/raw/cuad`, and every digest they require matched. Both pinned backbones were downloaded and checked by size and SHA-256. A check script then rebuilt v0's features and training plan with v0's own functions, one document group at a time:

| Artifact | v0 recorded | Rebuilt |
|---|---|---|
| Feature manifest | `c0fa3a88ba60064fb5ed1b7099473922e7c436174f944ea9371f808bd67b6818` | The same |
| Training plan | `fed73595ab8bd2c752ebce67dd912d28226b1a42ff619509100a2fa1a86ba7cf` | The same |
| Windows in each epoch | 18,519 | 18,519 |

v0's identity names Python 3.12.14 and the distro has 3.12.3, so the check wrote v0's version into the identity. The manifest covers the size and SHA-256 of every feature file, so the match shows the same bytes.

What changed:

- `analyzer_v1.py`, `_inference_v1.py` and `artifacts_v1.py` are new in `ml/clauseanchor_core/`. The seven v0 files are untouched.
- `ml/v1/` is new: assets, features, training, scoring, export, the smoke run and the CPU gate. It imports v0's sampler, loss, overflow recovery, checkpoints, evaluation and matching, and edits nothing in `ml/scripts/`.
- `ml/tests/test_v1_features.py` is new. The v1 feature code and analyzer keep every token of every catalogue question, for both arms.
- `V1_Experiment.md` and the config carry two amendments, both about arm B and both made before any training: the offset rules and one DeBERTa weight name.

Arm B's tokenizer and weights:

- The declared weight rule refused the real file. It holds 210 tensors: 198 encoder weights, 11 pretraining heads and one position table the model has no slot for. All are FP16, and no `position_ids` is stored.
- A control character at the start of a text moved every later offset one character early, with no error. After the fix, a scan of assigned code points one at a time and 300,000 random strings of awkward characters found no shifted offset. 83 of those strings are refused: each puts an accent mark after invisible characters, with no letter to join.
- Unknown tokens: 83 in `fit`, 9 in `dev_select`, 2 in `dev_cal`, 48 in `dev_policy`. Arm A has none.
- Both exported `tokenizer.json` files give the same ids and offsets as the pinned files on all four partitions, with neither `sentencepiece` nor `protobuf` installed.
- Window counts match the declared table for both arms.

Smoke runs, on three small `fit` documents and 20 questions of one small `dev_select` document. Each run built features, trained 5 updates, saved, resumed in the same process for 5 more, evaluated, exported a bundle and loaded it on the CPU. The analyzer's candidates equalled the ones scored from the features in all 20 categories.

| | Arm A | Arm B |
|---|---|---|
| Updates at effective batch 2, FP16 | 10 | 10 |
| Loss, first and last update | 12.25, 11.35 | 11.39, 9.59 |
| Overflow retries | 0 | 0 |
| Seconds an update after the first | 0.29 to 0.32 | 0.57 to 1.12, and one of 6.06 right after the resume |
| Total seconds | 103 | 166 |
| Peak process RAM | 4.07 GiB | 5.50 GiB |
| Peak GPU memory | 2.17 GiB | 5.57 GiB |
| Smoke bundle manifest | `80c7b19f...` | `d3c7ed8b...` |

The brief says to stop if RAM passes 10 GB. This was read as the run's own memory: the laptop already used more than 10 GB with its open apps, and the distro cannot reach 10 GB. The F1 figures of these runs mean nothing and are not recorded.

CPU gate, on mains power with the laptop idle. One untimed run, then the median of three:

| | v0 | Arm A | Arm B |
|---|---|---|---|
| Seconds, default threads (6) | 27.33 | 27.74 | 48.81 |
| Ratio to v0, limit 1.5 | 1 | 1.015 | 1.786 |
| Seconds on 2 threads | 36.45 | 35.82 | 104.63 |
| Ratio on 2 threads, not gated | 1 | 0.983 | 2.871 |
| Windows | 72 | 73 | 66 |
| Peak process RAM | 1.35 GiB | 1.34 GiB | 2.00 GiB |

Arm B's three runs on 2 threads were 68.4, 108.6 and 104.6 s, so that column is rough. Its three runs at default threads were within 0.2 s of each other. Tokenizing, windowing and decoding take 0.15 s of its 48.81 s, so the time is the model's.

Reviews of the diff:

- The over-engineering pass cut one single-caller function.
- A second reviewer found four defects, all fixed: the v1 shard check did not compare the saved source with the frozen group or check the array types, as v0 does; selection scoring bound the feature identity but not the feature manifest; a run with another batch size could be exported as selected; and the gate compared times already rounded to the millisecond, which does not change today's verdict.
- The third fix reaches further than the finding: `--full` and selection both need the declared batch and all of `fit` and `dev_select`.

The smoke runs and the gate above came before these fixes. Arm A then ran again on the final code: the same ten losses, the same analyzer parity, bundle manifest `b7889e52...`. An export for selection and a full run on the smoke features were both refused. The inference files, which the bundles record, did not change, so the gate timing stands. Arm B was not rerun, and the fixes touch nothing particular to it.

| Check | Result |
|---|---|
| `unittest`, Linux, fresh copy | 617 run, 77 skipped, 0 failures |
| `pytest`, Linux | 542 passed, 94 skipped |
| `test_v1_experiment.py` and `test_v1_features.py` with the backbones on disk | 17 passed |
| `ruff` 0.15.20 `check` on the new files | Clean |
| `ruff` 0.16.10, the backend's pin, `check` on the new files | 27 findings: 22 import order, 4 unused `noqa`, 1 dictionary loop |

`ml/` has no ruff settings of its own and its code has never been run through `ruff format`, v1 included. After the suite ran, four zero-width spaces typed into `test_v1_features.py` became `​` escapes; the file's syntax tree is the same.

- Limitations: nothing was trained beyond 10 updates, so nothing is known about either arm's accuracy. The ML suite did not run on Windows. Arm B can still refuse a text where an accent mark follows only invisible characters. Kaggle's Python version and session behaviour are still unchecked.
- Left on disk: the smoke checkpoints and bundles stay in the distro, in `/root/ca/ml-5d3` and `/root/ca/ml-5d3-suite`.
- Exact next action: 5-D4 writes the Kaggle notebook for arm A.

## 2026-12-08: Part 5-D4, the Kaggle notebook for arm A

At `90b7333`, from `.handoff/5-D_model_v1_prompt.md` and `V1_Experiment.md`. New: `ml/notebooks/train_v1_kaggle.ipynb` and `ml/tests/test_v1_notebook.py`. No file under `ml/v1/`, `ml/scripts/` or `ml/clauseanchor_core/` changed, and neither did the declaration. The notebook has not run on Kaggle.

What the notebook does, in cell order:

- Clones the public repository at the commit named in its first code cell, `90b7333`.
- Builds a Python 3.12 environment, installs torch 2.9.1+cu126 and then `requirements-train.txt`.
- Rebuilds the frozen splits with v0's scripts, downloads the pinned backbone, checks the declared hashes and builds the `fit` and `dev_select` features. A digest of the feature manifest must equal the laptop's, `23575f24...`.
- Trains arm A with checkpoints in `/kaggle/working`, scores `dev_select`, exports the bundle, zips it and writes `run_summary.json`.

Choices the brief did not make:

- The brief asks for a stop if Kaggle's Python is not 3.12. Kaggle's published image files, read 8 December 2026, give the notebook kernel Python 3.13 and still ship `python3.12`. A stop on the kernel version would end every run, so the notebook builds its environment on `python3.12` and stops when there is none.
- Microbatch 8. The effective batch stays 16, as declared.
- Only `fit` and `dev_select` features are built. `dev_cal` and `dev_policy` belong to 5-D5.
- The projection comes after 200 updates: the updates left, plus the `dev_select` passes left at 0.6 of a training window's time, the ratio measured on the laptop. Over 10 hours, the notebook stops.
- At hour 11 the notebook kills whatever it is running. A call into `v1_train` can last hours and the notebook gets no say until it returns. `v1_train` saves every 250 updates or 15 minutes, so the kill loses at most that much.
- A training failure does not raise, so that the version still completes with its checkpoints. The summary says `failed`.
- `CA_` environment variables move the folders and shorten the run away from Kaggle (`Pipeline.md`). Kaggle sets none of them.

Tests on the laptop (WSL, RTX 3050 6 GB), running the notebook's code cells in order:

| Run | Result |
|---|---|
| Clone and install from an empty folder | 840 s; the same packages as the 5-D3 training environment, apart from `pyflakes` |
| Rebuild and features | Declared-hash tests pass (1 skipped without arm B's files); `fit` 494,745 and `dev_select` 46,217 windows, 3.7 GB |
| 10 updates over two sessions, full `dev_select` score, export | `finished`; the zip matches its SHA-256, the unzipped bundle loads and analyzes, and the score recomputes from its rows |
| Continuation guards | A stop with a message for `CONTINUE_RUN` with nothing attached, an attached run without it, another GPU, and one changed byte in a checkpoint |
| Projection limit set to 0 | `stopped_projection` at step 5 |
| Deadline in a setup step, then in training | The setup step is killed with a message; training ends as `paused_for_time` with its checkpoints |
| Training process made to fail | `failed` with the error, and the notebook ends |

The feature digest stop also fired once for real: the first pass ran before the digest was filled in.

GPU memory peaked at 3,298 MiB in a run that only trained and 5,876 MiB in one that went on to score, desktop use included. A checkpoint is 1.49 GB, at most two are kept, and the zip is 500 MB. Ten updates say nothing about speed on Kaggle or about accuracy.

Reviews of the diff:

- The over-engineering pass cut one environment setting and one summary field.
- A reread found that the last cell raised when the training process was killed, which could have cost the version its checkpoints. Fixed.
- A second reviewer found that the notebook checked the time only between 1,000-update pieces, so a slowdown could pass 12 hours. Fixed with the hour 11 kill.
- Its second pass found that the kill covered training alone, and that any process that died after hour 11 was reported as a pause to continue from. Fixed: one deadline covers each process the notebook starts, and a pause needs a kill by that timer and a saved checkpoint. These two fixes had tests and no third review.

| Check | Result |
|---|---|
| `test_v1_notebook.py`, Windows | 9 passed |
| `ruff` 0.15.20 `check` on the new files | Clean |
| `unittest`, Linux, fresh copy | 626 run, 77 skipped, 0 failures |
| `pytest`, Linux | 551 passed, 94 skipped |

- Limitations: not checked on Kaggle are `python3.12` in the live image, the menu names, adding a version's own output as input, whether a failed or overlong version keeps its output, the P100 with this torch build, and the speed of either GPU. No full epoch, and so no in-training `dev_select` evaluation, has run through the notebook.
- Left on disk: the part's own copies in the distro, `/root/ca/ml-5d4` and `/root/ca/ml-5d4-suite`, are deleted.
- Exact next action: Aryan runs the notebook on Kaggle and puts the three files in `data/processed/cuad/kaggle_v1_a/`. Then 5-D5.
