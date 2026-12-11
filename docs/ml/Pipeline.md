# ML pipeline: raw CUAD to an exported bundle

This is the order the scripts run in, what each one reads and what it writes. Sections 1 to 7 describe the v0 code as it stood on 7 December 2026. Section 8 lists the v1 code added on 8 December 2026. Part 5-D3 ran sections 1 and 2 in WSL2 and got v0's digests.

Read section 7 before planning v1. Most of this chain is pinned to v0 and cannot produce v1 as it stands.

## Before you start

- Python 3.12. Run every command from the repository root.
- Work in a Git clone, not a downloaded ZIP. Most scripts from step 2.1 on call `git check-ignore` and refuse to write a file that Git does not ignore.
- Install the local package: `python -m pip install --no-deps -e ./ml`. Several scripts import `clauseanchor_core`, and not all of them find it on their own.
- Windows Application Control blocks scikit-learn on the laptop. Anything that imports it runs on Kaggle or another Linux machine. WSL was removed from the laptop on 10 December 2026: do not use it or Docker, which depends on it.
- Section 1 needs only PyYAML and the standard library, and it ran on native Windows Python 3.12.10 on 10 December 2026 with every digest matching. That run used the system numpy 2.5.0 and scipy 1.18.0, not the training pins (numpy 2.3.5, scipy 1.17.0), for the step that re-matches saved candidates to gold answers with `match_counts`, which needs scipy. That re-match gave zero differing rows.
- Two v1 test files skip tests on the laptop for reasons that are not Application Control. `test_v1_features.py` and `test_v1_experiment.py` need `models/cuad_clean_backbone/roberta-base/` and `deberta-v3-base/` (downloaded by `ml/v1/v1_assets.py`) and the `sentencepiece` package. In the system Python, `tokenizers` and `transformers` are missing as well, so 13 of 17 tests skip there and 5 of 17 in `C:\dev\venvs\clauseanchor-ml`. `BuildLog.md`, 10 December 2026, lists each one.
- A script does not overwrite an output. If a rerun would produce different content, it stops.
- Every output below is ignored by Git unless the table says "tracked".

| Install | For |
|---|---|
| `ml/requirements-data.in` | Section 1 |
| `ml/requirements-train.txt` | Sections 1 to 4 on a Linux GPU. Install torch first, as its header shows. It includes the data file |
| `ml/requirements-baseline.txt` | The tests and section 5, on a CPU |
| `ml/requirements-inference.txt` | Loading an exported bundle |
| The backend packages, as in `CandidateAPIIntegration.md` | Step 5.11 |

In the tables, `P/` is `data/processed/cuad/` and every command starts with `python ml/scripts/`.

## 1. Source and splits

| Step | Command | Reads | Writes |
|---|---|---|---|
| 1.1 | `download_cuad.py` | `ml/configs/data.yaml`, Hugging Face | `data/raw/cuad/CUAD_v1/CUAD_v1.json` and `data/raw/cuad/source_manifest.json` (both tracked, so a clone already has them) |
| 1.2 | `download_cuad_official.py` | 1.1, the authors' `data.zip` from GitHub | `data/raw/cuad/official/`: `data.zip`, `train_separate_questions.json`, `test.json`, `manifest.json` |
| 1.3 | `audit_cuad_categories.py` | 1.1, 1.2, the authors' `category_descriptions.csv` | The CSV in `data/raw/cuad/official/`, and `P/category_audit.json` |
| 1.4 | `review_cuad_similarity.py` | 1.1, 1.2 | `P/similarity_candidates.json`, `P/similarity_review.md` |
| 1.5 | `review_cuad_titles.py` | 1.4, `cuad_family_manifest_v1.json` | `P/title_candidates.json`, `P/title_review.md` |
| 1.6 | `check_cuad_families.py` | 1.4, 1.5, `cuad_family_manifest.json` | Nothing. A check |
| 1.7 | `prepare_cuad_pool.py` | 1.3 to 1.5, both family manifests, `catalogue.json`, `category_questions.json`, the review notes in `docs/ml/` | `P/preparation_pool.json`, `P/preparation_report.json` |
| 1.8 | `propose_cuad_splits.py` | 1.7, `cuad_split_policy.json` | `P/split_proposal.json`, `P/split_report.json` |
| 1.9 | `freeze_cuad_splits.py` | 1.8, `cuad_split_freeze.json` | `P/frozen_v1/`: `manifest.json`, `fit.json`, `dev_select.json`, `dev_cal.json`, `dev_policy.json` |

Configs named without a folder are in `ml/configs/`.

The code already checks a rebuild against v0. 1.2 requires the archive SHA-256 in `data.yaml`. 1.7 requires the family manifests and the note digests. 1.9 rebuilds steps 1.7 and 1.8 in memory and requires the five digests in `cuad_split_freeze.json`. A wrong input stops the chain.

## 2. Backbone, features and training samples

| Step | Command | Reads | Writes |
|---|---|---|---|
| 2.1 | `prepare_cuad_training_assets.py` | `cuad_training_source.json`, Hugging Face (about 502 MB) | `models/cuad_clean_backbone/roberta-base/`, `P/training_assets.json` |
| 2.2 | `prepare_cuad_features.py` | 1.9, 2.1 | `P/features_v1/`: one folder of arrays for each document group, `identity.json`, `manifest.json`, `report.json` |
| 2.3 | `prepare_cuad_training_plan.py` | 2.2 | `P/training_plan_v1/`: `coverage.json`, `fit_index.json`, `epoch_1.json` to `epoch_3.json`, `manifest.json` |

2.1 checks each backbone file against its recorded size and SHA-256. 2.2 uses the CPU only. Pass `--run-name` to 2.2 or 2.3 to write elsewhere, and `--feature-run` to point 2.3 at it.

The features record the exact Python version. Steps 2.3, 3.1 and 3.2 refuse features made by another patch release, so run 2.2 to 3.3 on one machine.

## 3. Training and decoder validation

| Step | Command | Reads | Writes |
|---|---|---|---|
| 3.1 | `smoke_cuad_training.py --device cuda` | 2.1 to 2.3 | `P/training_smoke_v1/report.json`. Two updates, no checkpoint |
| 3.2 | `train_cuad.py --device cuda --full` | 2.1 to 2.3 | `P/clean_training_v1/`: `identity.json`, `latest.json`, `checkpoints/` |
| 3.3 | `validate_cuad_decoder.py --full` | 1.9, 2.2, 3.2 | `P/decoder_validation_v1/`: `identity.json`, `questions/`, `report.json` |

3.2 trains on `fit`, scores all of `dev_select` after each epoch and keeps the checkpoint with the best macro F1. It saves every 250 updates or 15 minutes and keeps two checkpoints. Add `--resume` to continue. Without `--full` it stops after two updates.

Steps 3.1 to 3.3 default to CUDA. 3.1 and 3.2 train at batch size 2 (`--batch-size` takes 1 or 2), and 3.3 scores at batch size 4. Each takes `--run-name` and flags that name its input runs.

A resumed run must match the saved identity, GPU name included. A Kaggle session that comes back on another GPU type is refused.

3.3 runs two questions unless you pass `--full`. Add `--resume` after a stopped run.

## 4. Export

| Step | Command | Reads | Writes |
|---|---|---|---|
| 4.1 | `export_candidate_analyzer.py` | 2.1, 3.2, 3.3, `catalogue.json`, `category_questions.json`, `requirements-inference.txt` | `models/clauseanchor_candidate_v0/`, `P/candidate_adapter_v0/export_receipt.json` |
| 4.2 | `smoke_candidate_analyzer.py` | 4.1 | `P/candidate_adapter_v0/smoke-cpu.json` |

The bundle holds `model.safetensors`, the config, the tokenizer files, the two category files, the decoder settings, the provenance record and a manifest. The app loads it through `clauseanchor_core`, which checks every file against the manifest digest.

4.1 runs only for v0: it requires `checkpoint-000022` and the recorded decoder validation identity.

## 5. Evaluation and release, as v0 ran them

| Step | Command | Reads | Writes |
|---|---|---|---|
| 5.1 | `review_cuad_decoder.py` | 1.9, 3.2 | `P/decoder_review_v1/report.json` |
| 5.2 | `diagnose_cuad_scores.py` | 3.2, 3.3 | `P/score_diagnostic_v1/` |
| 5.3 | `review_cuad_errors.py` | 5.2 | `P/error_review_v1/` |
| 5.4 | `experiment_cuad_decoder.py` | 3.3 | `P/decoder_boundary_v1/` |
| 5.5 | `assess_cuad_calibration.py --full` | 2.2, 4.1, 5.4 | `P/calibration_v1/` |
| 5.6 | `evaluate_candidate_policy.py --full` | 2.2, 4.1, 5.5 | `P/candidate_policy_v1/` |
| 5.7 | `prepare_cuad_baseline.py` | 1.2, `cuad_baseline_source.json` (about 447 MB) | `models/cuad_baseline/`, `data/external/cuad_baseline/`, `P/baseline_assets.json` |
| 5.8 | `run_cuad_final_evaluation.py --full` | 4.1, 5.6, 5.7 | `P/final_evaluation_v1/` |
| 5.9 | `package_candidate_release.py` | 4.1, 5.8 | `P/candidate_release_v0/package/` |
| 5.10 | `check_candidate_release.py` | 5.9 | `P/candidate_release_v0/cpu_check/` |
| 5.11 | `smoke_candidate_api.py` | 4.1, 5.10, `backend/` | `P/candidate_api_v0/` |

Steps 5.4, 5.5, 5.6 and 5.8 each carry a deadline in their config, from 31 October to 5 November 2026. After it, they only verify an existing result. None of them can start a new run now.

The released-model baseline is a separate side chain: 5.7, then `evaluate_cuad_baseline.py`, `smoke_cuad_baseline.py` and `run_cuad_baseline.py`.

## 6. Scripts outside the chain

| Script | Does |
|---|---|
| `verify_sources.py`, `inspect_cuad.py`, `audit_cuad_questions.py` | Read-only checks of the source |
| `build_cuad_inventory.py` | Writes `P/inventory.json`. No later step reads that file. Other scripts import its loader |
| `build_category_questions.py` | Wrote `ml/configs/category_questions.json` (tracked) |
| `check_catalogue.py`, `check_contract.py`, `check_scope_fixtures.py`, `make_fixture.py` | The core contract, the catalogue and the fixtures |
| `cuad_*.py` | Modules the steps import |

## 7. What v1 cannot reuse

**Do not edit a file in `ml/scripts/`.** The decoder validation identity records a digest of every script that was there when it ran, and other steps record digests of the ones they use. The app does not load these files. v0's evidence points at them, so an edit breaks the proof and the reruns. v1 code goes in new files.

**Do not edit the review notes in `docs/ml/`** that `cuad_family_manifest.json` lists under `evidence_documents`. Step 1.7 hashes them.

The gaps between this chain and v1. The DeBERTa facts here and below were read from the model repository and its tokenizer on 7 December 2026. No file in this repository records them until 5-D2 declares arm B.

| v1 needs | The v0 code has |
|---|---|
| A 128-token question limit | 64 in the feature policy, the tokenizer wrapper, `cuad_training_source.json` and the core's decoder settings |
| DeBERTa-v3 for arm B | RoBERTa classes in training, decoder validation, export and the core |
| Safetensors weights to start from | `microsoft/deberta-v3-base` at `8ccc9b6f36199bec6961081d44eb72fb3f7353f3` publishes `pytorch_model.bin` (371 MB) and no safetensors file |
| Span offsets that match RoBERTa's | The DeBERTa-v3 tokenizer keeps the leading space inside a token's offsets |
| 3 special tokens in a question and context pair for DeBERTa | 4, written into the window arithmetic |
| A 10-update smoke at effective batch 2 that checkpoints and resumes | Effective batch 16, fixed. The smoke script saves no checkpoint |
| Calibration, policy and test runs | Dated, and pinned to v0's identities |
| A bundle the app can load | `verify_bundle` accepts one format, `clauseanchor-candidate-only-v0`, and one checkpoint |

The v0 bundle records a digest of seven files in `ml/clauseanchor_core/`, and the app refuses the bundle if any of them changes. v1 support has to arrive in new core files that leave those seven untouched, or v0 stops loading. The same holds for any other phase that edits `analyzer.py` or `contract.py`.

Question lengths under the DeBERTa-v3 tokenizer: 8 of the 46 are over 64 tokens, the longest is 102 (exclusivity) and none is over 128. The v0 RoBERTa tokenizer cuts 11 at 64, the longest at 106 (measured 27 November 2026).

## 8. v1

The rules are in `V1_Experiment.md`. Every command starts with `python ml/v1/`, takes `--arm A` or `--arm B` where it applies, and needs section 1 done.

| Step | Command | Reads | Writes |
|---|---|---|---|
| 8.1 | `v1_assets.py` | The pinned backbone of the arm, from Hugging Face | `models/cuad_clean_backbone/` |
| 8.2 | `v1_features.py` | 1.9, 8.1 | `P/features_v1_arm_a/` or `_b/`. `--survey` counts windows and writes nothing |
| 8.3 | `v1_train.py --full` | 8.1, 8.2 | `P/training_v1_arm_a/` or `_b/`. `--resume` continues; without `--full` it stops after two updates |
| 8.4 | `v1_score.py` | 8.2, a finished 8.3 | `selection_score.json` in the training folder |
| 8.5 | `v1_export.py` | A finished 8.3 | `models/clauseanchor_candidate_v1_a/` or `_b/`, in the format `clauseanchor-candidate-only-v1` |
| 8.6 | `v1_smoke.py` | 1.9, 8.1 | 10 updates on a few documents, then `P/smoke_v1_report_a.json` or `_b` |
| 8.7 | `v1_cpu_gate.py --v0 <dir> --arm A=<dir>:<digest>` | Bundles | The timing against v0. Linux or native Windows; the report names the peak memory measure it used. Needs CPU torch and the pins of `requirements-inference.txt` |
| 8.8 | `v1_evaluate.py phase1 --zip <bundle zip> --work <dir>` | The training bundle zip, 1.9 | Calibration on `dev_cal`, then the candidate-only policy on `dev_policy`: `phase1_report.json`, `phase1_frozen.json`, `phase1_records.zip` |
| 8.9 | `v1_evaluate.py phase2 --zip <bundle zip> --work <dir> --frozen <phase1_frozen.json> --frozen-sha256 <hex>` | 8.8 and the official test file from 1.2 | The official test, once: `phase2_report.json`, `phase2_records.zip`. It refuses to start unless the frozen record, bundle and code are as phase 1 froze them. `--check-only` stops after that check |
| 8.10 | `python ml/v1_close/final_analysis.py --run-dir <dir> --v0-zip <model-v0 zip> --scratch <dir>` | The files of 8.8 and 8.9, 8.5's bundle zip, the `model-v0` release archive | `final_analysis.json`: recomputes every figure of 8.8, 8.9 and the selection score from the saved records, then the paired bootstrap of the ship decision. No model runs. It sits outside `ml/v1/` because the frozen record hashes every file there |

On Kaggle, arm A runs through `ml/notebooks/train_v1_kaggle.ipynb`, whose first cell holds the clicks, the files to download and how to continue in a second session. The notebook runs a pinned commit: section 1, then 8.1, 8.2 for `fit` and `dev_select`, 8.3 to 8.5, and a zip of the bundle. It builds its own environment on Python 3.12 and keeps the checkpoints in `/kaggle/working/`.

To run it away from Kaggle, on Linux with an NVIDIA GPU, execute its code cells in order with these set. `CA_SCRATCH`, `CA_WORKING` and `CA_INPUT` replace the three Kaggle folders, `CA_VENV` names an existing training environment, and `CA_SMOKE_UPDATES=10` stops training at 10 updates and still scores and exports. `CA_HARD_STOP_HOURS` replaces the hour 11 stop and `CA_MAX_PROJECTED_HOURS` the 10-hour projection limit.

Steps 8.8 and 8.9 run on Kaggle through `ml/notebooks/evaluate_v1_kaggle.ipynb`, one committed version for each phase. Its first cell holds the clicks, the four files to download after phase 1 and the three after phase 2. It saves one record a question and a second session finishes the same run. `--limit N` and `--device cpu` run a few questions of 8.8 on the laptop and write no frozen record.

Where each step runs since 10 December 2026: section 1, hash checks and recomputing metrics from saved candidates run on the laptop in native Windows Python. The CPU gate runs on the laptop in a CPU torch environment (`C:\dev\venvs\clauseanchor-ml`, outside the repository). That environment holds the pins of `requirements-inference.txt` and also scipy 1.17.0, which the smoke runs of 8.8 need and the original plan did not list. Training, 8.8 and 8.9 run on Kaggle. 8.10 runs on the laptop in the same CPU environment.

The app does not load a v1 bundle yet. 5-D6 adds that.
