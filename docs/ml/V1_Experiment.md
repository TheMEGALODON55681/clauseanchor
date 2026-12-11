# Model v1: the declared experiment

Declared on 8 December 2026, before any v1 training. `ml/configs/cuad_v1_experiment.json` holds the same rules in machine-readable form, with every hash. If the two disagree, stop and fix them before training.

A change after the first Kaggle training run starts is a dated amendment with its reason. Nothing changes after the official test is opened.

## What v1 tries

v0 cuts 11 of the 46 category questions at 64 tokens, cap on liability and uncapped liability among them. v1 raises the limit to 128 tokens and trains two arms:

| Arm | Backbone | Question limit | What it isolates |
|---|---|---|---|
| A | `FacebookAI/roberta-base` at `e2da8e2f811d1448a5b465c236feacd80ffbac7b`, the v0 revision | 128 | The longer questions, against v0 |
| B | `microsoft/deberta-v3-base` at `8ccc9b6f36199bec6961081d44eb72fb3f7353f3` | 128 | A stronger backbone in the same size class |

No catalogue question is longer than 106 tokens for arm A or 102 for arm B. `ml/tests/test_v1_experiment.py` fails when a question is added or changed, until someone counts it again.

## What both arms share

- The frozen splits and family manifest that v0 used.
- v0's training policy: seed 42, 3 epochs, effective batch 16, learning rate 2e-5, 10 percent warmup, linear decay, weight decay 0.01, gradient clipping at 1.0, gradient checkpointing, FP16 with overflow recovery.
- v0's sampling rule, applied to each arm's own features.
- v0's rule for picking an epoch: the best macro F1 on `dev_select`, with the decoder v0's training used, which is not the app's.
- A 512-token window, 128 tokens of overlap, answers of at most 256 tokens.

An arm that cannot train in FP16 with the overflow recovery counts as an unfinished run. Another precision needs an amendment before the first Kaggle run. The 5-D3 smoke of arm B runs on the laptop GPU in FP16, because an overflow does not show on the CPU.

The learning rate for B is 2e-5, the value on the `deepset/deberta-v3-base-squad2` model card (extractive QA on SQuAD 2.0). Neither arm gets a sweep.

## Window cost, measured

Each window holds 512 tokens less the question's own length and the special tokens (4 for RoBERTa, 3 for DeBERTa). A higher limit therefore changes only the questions that were cut. Counted on 8 December 2026:

| Partition | Documents | v0 windows | A | B |
|---|---|---|---|---|
| `fit`, before sampling | 269 | 489,653 | 494,745 | 392,469 |
| `dev_select` | 39 | 45,748 | 46,217 | 37,625 |
| `dev_cal` | 38 | 68,405 | 69,097 | 56,527 |
| `dev_policy` | 38 | 54,622 | 55,191 | 48,347 |

A needs about 1 percent more windows than v0. The brief estimated 25 percent, which would hold only if every window gave up room for 128 question tokens. B needs 11 to 20 percent fewer windows than v0. Its time per window is not measured yet.

The v0 column matches the counts v0 recorded for the three development splits, which checks the counting method.

## Arm B: loading the weights safely

DeBERTa-v3 base publishes `pytorch_model.bin`, a pickle file, and no safetensors file. Arm B loads it like this:

1. Download four files at the pinned revision: `config.json`, `pytorch_model.bin`, `spm.model`, `tokenizer_config.json`.
2. Check the size and SHA-256 of each before anything opens it.
3. Load with `torch.load(..., map_location="cpu", weights_only=True)` on torch 2.9.1. Nothing that unpickles freely touches the file.
4. Require a mapping of names to tensors, and cast floating tensors to float32.
5. Require every encoder tensor (names under `deberta.`). Drop the pretraining heads, under `lm_predictions.` and `mask_predictions.`. Drop a stored `deberta.embeddings.position_ids` only if it equals the model's own. Any other key refuses the file. These names are not yet checked against the file: if they differ, the load fails, and a change needs an amendment before the first Kaggle run. They differed by one name: see Amendments.
6. Create the two-output answer head under seed 42.
7. Save the trained model as `model.safetensors`. No pickle goes into a bundle or a release.

Two properties of the DeBERTa tokenizer need a rule:

- Its token offsets include the leading space. Training targets and inference both move each context token's start past that space. Four more offset rules were added on 8 December 2026: see Amendments.
- Its fast form returns an unknown token for some characters that the slow form spells out in bytes. The library also warns of a "Mistral regex" problem on a local load. Leave its `fix_mistral_regex` flag off.

5-D3 records the unknown tokens on `dev_select`, checks that every non-space character still falls inside some token's offsets, and checks that the exported `tokenizer.json` gives the same ids as the pinned files with only the inference packages installed.

## CPU gate

An arm may take at most 1.5 times as long as v0 on the project laptop's CPU.

- Document: the median-length `dev_select` document (37,211 characters; the config holds its id and hash).
- Work: one analysis call for Document Name, Governing Law and Cap on Liability, batch size 1.
- Timing: one untimed run, then the median of three, with v0 timed in the same session.
- Recorded and not gated: peak memory, windows, threads, and the same timing on 2 threads, which is what the Azure replica has.

The gate runs twice. In 5-D3 it uses each arm's smoke bundle, and an arm over the limit is not trained. At the start of 5-D5 it uses each trained bundle, and an arm over the limit is not eligible.

Note, 10 December 2026: the 5-D3 gate ran under WSL2. WSL was then removed from the laptop, and the second check ran on native Windows 11 on the same CPU (Intel Core i5-13420H, mains power), with CPU torch 2.9.1 in a Python 3.12 environment outside the repository. The ratio is what is gated, and v0 was timed in the same session as arm A. The two runs differ in operating system, thread count (6 under WSL, 8 on Windows) and peak memory measure (peak resident set under WSL, peak working set on Windows), so only their ratios compare. This is a note and no rule changed.

## Selection on dev_select

An arm is eligible when its run finished, both CPU checks passed, and it shows at most 2,061 false highlights on the 39 documents (v0's 1,874 plus 10 percent).

Among eligible arms, the higher anchored micro F1 wins. Candidates are the ones the app would show: exact duplicates removed, margin above 0, no overlaps, no cap. A candidate matches a gold span one to one at a character overlap (IoU) of 0.5 or more, counted by v0's unchanged `match_counts` function. v0 scores 37.49 percent on this measure.

A difference of 0.5 points or less goes to the arm that was faster in the second CPU check. If no arm is eligible, there is no v1, the test stays closed, and the negative result is published.

## Calibration and operating policy

Calibration refits on `dev_cal` with v0's method and gate, unchanged. The result is published and changes nothing: v1 confidence is null whether the gate passes or fails.

The operating policy on `dev_policy` is v0's candidate-only policy: review candidates, null confidence, no accepted findings, no absence decisions, no threshold search.

## Official test and ship rule

The test runs once, after selection, calibration and policy are frozen. The freeze records the bundle's manifest hash, the hashes of the v1 code and of the config, and the three reports. The v1 analyzer reads the original test text, one category per call, with no window limit.

A resume only finishes the same frozen run. After the first test question, nothing that can change a prediction or a score changes. A run that cannot finish is reported as incomplete, and v1 does not ship.

v1 replaces v0 in the app only if both hold on the full official test:

- Anchored micro F1 above 3594/10817, which is v0's 33.22548 percent.
- No more than 6,377 false highlights (v0's count, 62.52 a document).

Otherwise v1 is recorded as a negative result and v0 stays.

The report also gives a 95 percent interval for the difference between the two micro F1 values. It resamples the 99 contract families, 2,000 times, with seed 20261029, using the same draw for both models. v0's counts per family come from the final report in the `model-v0` release (canonical SHA-256 `83d670a3...`), so v0 does not run again. The interval changes wording only: if its lower end is zero or below, the README and the Accuracy page say the gain is within sampling noise.

The report shows the full set and the 93-document sensitivity set, v0 beside v1, and the change in each of the 11 categories whose questions v0 cut. The per-category figures are descriptive and gate nothing.

Record, 11 December 2026: the official test ran once, on Kaggle, from the frozen phase 1 record (`phase1_frozen.json`, SHA-256 `9605e280...1365d3`). v1 shows an anchored micro F1 of 36.20 percent (3392/9371, above 3594/10817) and 5,032 false highlights (at most 6,377), so the declared rule is met and v1 may replace v0. The paired interval for the F1 gain is +2.02 to +4.02 points. Nothing was declared or changed after the test opened. `V1_FinalEvaluation.md` holds the full results.

## Deadlines

All times are 23:59:59 IST.

| Step | Deadline | If missed |
|---|---|---|
| Calibration | 22 December 2026 | Recorded as not assessed. Confidence is null either way |
| Operating policy | 23 December 2026 | The candidate-only policy applies |
| Official test | 31 December 2026 | No v1 ships under this declaration. A new date needs an amendment made before any test access |

## Where things run

Kaggle runs training (one arm per notebook version), selection scoring, calibration, the policy run and the test, saving a record per question so that a stopped run can resume. The laptop runs the 5-D3 smoke runs and both CPU checks, checks hashes, recomputes metrics from the saved candidates and holds the docs.

The 5-D4 notebook needs Python 3.12, one GPU type for the whole of an arm's run, and a stop before the session limit that passes the checkpoint to the next session with its hashes checked. Kaggle's Python version and session behaviour are not checked yet.

## Code

The app refuses the v0 bundle if any of seven core files changes. v1 therefore arrives in new files:

| File | Holds |
|---|---|
| `ml/clauseanchor_core/analyzer_v1.py` | The v1 analyzer |
| `ml/clauseanchor_core/_inference_v1.py` | Tokenizers, windows and the model for both arms. It imports the unchanged v0 decoder functions |
| `ml/clauseanchor_core/artifacts_v1.py` | The check of a `clauseanchor-candidate-only-v1` bundle |

5-D3 adds a test that the v1 feature code and analyzer keep every token of every catalogue question. The test added now checks the recorded counts, not code that does not exist yet.

Features, training, scoring and export go in a new `ml/v1/` folder. Nothing is added to or edited in `ml/scripts/`, because a v0 identity records every script there. No v0 config, report, identity or doc changes.

5-D6 needs three things the brief does not list: a backend change that picks the analyzer by the bundle's format, new packaging scripts (the current ones are pinned to v0), and a named exception to the rule against editing `.github/`, for the model digest in the image workflow.

## What the result cannot show

- The official test has been read once, for v0. The longer question limit was chosen from what that reading showed: 1,122 test questions were cut. v1's test result is a second look at the same set and not a fresh confirmation.
- `dev_select` picks both the epoch within an arm and the winning arm.
- Each arm is trained once. Differences between runs of the same setup are not measured, so a gap between A and v0 cannot be put down to the question limit alone.
- v0 was trained on another GPU with its own microbatch.

## Where this differs from the brief

These choices were made in the plan review on 8 December 2026 and replace the brief's wording.

| Brief | Declared |
|---|---|
| A passed calibration turns confidence on | Confidence stays null in v1 |
| Test scored both ways, as v0 was | Only the app's analyzer is scored. v1 has no official AUPR |
| CPU gate on "the 3-category smoke set" | A fixed `dev_select` document, checked before and after training |
| No rule for a winner that breaks a limit | Eligibility first, then the metric |
| Ship rule on two rounded figures | The same rule on exact counts, plus the interval |
| Kaggle for training | Kaggle for training and every model run in 5-D5 |
| About 25 percent more windows | About 1 percent for A, measured |

Left for later: confidence in the app and the CUAD authors' scoring path for v1.

## Amendments

### 8 December 2026, 5-D3, before any training: arm B offsets

The pinned DeBERTa tokenizer deletes control and zero-width characters and joins accent marks to their letter. Those characters then sit in no token, so the declared check would refuse ordinary text. A deleted control character at the start of a text also moved every later offset one character early, with no error.

Arm B gains four rules, the same in training targets and at inference:

- A character that sits in no token, right after one, joins that token.
- A character the tokenizer deletes, which no token reaches, counts as a space.
- The spaces and deleted characters that open a text reach the tokenizer as plain spaces, one for one, so no offset moves.
- Wide and no-break spaces reach it as plain spaces too. Otherwise an accent mark after one disappears with it.

Measured on 8 December 2026: all four partitions give the declared window counts, and their token ids and offsets are the same with and without the last two rules. Text where an accent mark follows only invisible characters can still be refused. No document in the four partitions does that.

### 8 December 2026, 5-D3, before any training: one DeBERTa weight name

The published file holds `deberta.embeddings.position_embeddings.weight`, a 512 by 768 table. The pinned config sets `position_biased_input` to false, so the model has no weight of that name, and step 5 refused the file. Step 5 now drops that one name, only when the config says so. The rest of the rule stands: 198 encoder tensors load, 11 pretraining-head tensors are dropped, and the two-output answer head is new.
