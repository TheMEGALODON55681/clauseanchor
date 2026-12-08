"""Resumable v1 training: v0's policy, loss, overflow recovery and checkpoints.

Run: python ml/v1/v1_train.py --arm A --full          (--resume continues)
Without --full it stops after two updates. Epochs are picked as v0 picked them:
macro anchored-span F1 on all of dev_select, with v0's training decoder.
"""

import argparse
from contextlib import ExitStack
import hashlib
import importlib.metadata
import json
import math
import os
import random
import time

from v1_common import BASE, CONFIG, REPO, canonical_sha256, code_sha256, frozen_bundle, read_json, require

import numpy as np
import torch

import cuad_checkpoints as checkpoints
from cuad_development import POLICY as DECODE_POLICY, evaluate
from cuad_training import FitWindowDataset, collate_windows, make_optimizer, optimizer_update
from prepare_cuad_baseline import verify_ignored_assets
from prepare_cuad_features import NEGATIVE, POSITIVE
from prepare_cuad_training_plan import POLICY as SAMPLING_POLICY, sample_epoch
from run_cuad_baseline import atomic_json, run_lock
from smoke_cuad_baseline import runtime_versions
from train_cuad import POLICY, initial_progress, learning_rate, record_evaluation
import v1_assets
import v1_features

CODE = ("ml/v1/v1_train.py", "ml/v1/v1_assets.py", "ml/v1/v1_features.py",
        "ml/clauseanchor_core/_inference_v1.py", "ml/clauseanchor_core/artifacts_v1.py",
        "ml/scripts/train_cuad.py", "ml/scripts/cuad_training.py", "ml/scripts/cuad_development.py",
        "ml/scripts/cuad_checkpoints.py", "ml/scripts/prepare_cuad_training_plan.py")


def check_declared():
    declared = CONFIG["training"]
    require(all(declared[k] == POLICY[k] for k in ("seed", "epochs", "effective_batch", "learning_rate",
                                                   "warmup_ratio", "weight_decay", "max_gradient_norm",
                                                   "early_stop_patience")), "v0's policy differs from the declaration.")


def is_declared(effective_batch, feature_identity, frozen):
    """The only runs that may be selected: the declared batch, on all of fit and dev_select."""
    return effective_batch == POLICY["effective_batch"] and all(
        feature_identity["groups"].get(split) == [canonical_sha256(g) for g in frozen[split + ".json"]["groups"]]
        for split in ("fit", "dev_select"))


def fit_samples(root, manifest):
    """The records v0's sampler reads, taken from this arm's own fit shards."""
    records, shards, offset = [], [], 0
    for entry in manifest["partitions"]["fit"]:
        directory = root / entry["path"]
        group = read_json(directory / "source.json")["source_group"]
        status = np.load(directory / "window_index.npy", allow_pickle=False)[:, 2]
        ranges = np.load(directory / "question_ranges.npy", allow_pickle=False)
        for (begin, end), question in zip(ranges.tolist(), (q for p in group["paragraphs"] for q in p["questions"])):
            records.append({"partition": "fit", "question_id": question["question_id"],
                            "is_impossible": not question["answers"],
                            "positive_indices": np.flatnonzero(status[begin:end] == POSITIVE) + begin + offset,
                            "negative_indices": np.flatnonzero(status[begin:end] == NEGATIVE) + begin + offset})
        shards.append({"path": entry["path"], "global_window_start": offset, "global_window_end": offset + len(status)})
        offset += len(status)
    return records, shards


def check_progress(progress, sizes, effective):
    epoch, offset = progress["epoch"], progress["offset"]
    require(0 <= epoch <= len(sizes), "Invalid epoch cursor.")
    if epoch < len(sizes):
        require(0 <= offset <= sizes[epoch] and (offset % effective == 0 or offset == sizes[epoch]),
                "Cursor is inside an optimizer update.")
    steps = sum(math.ceil(n / effective) for n in sizes[:epoch]) + math.ceil(offset / effective)
    require(progress["global_step"] == steps and progress["examples_seen"] == sum(sizes[:epoch]) + offset
            and len(progress["history"]) == epoch and math.isfinite(progress["epoch_loss_sum"]),
            "Saved progress disagrees with the sample position.")


def run(repo, arm, feature_run, run_name, device_name="cuda", batch_size=2, eval_batch_size=4,
        resume=False, limit=2, effective_batch=POLICY["effective_batch"]):
    check_declared()
    require(device_name in ("cpu", "cuda") and batch_size > 0 and effective_batch % batch_size == 0
            and eval_batch_size > 0, "Invalid batch/device settings.")
    require(limit is None or limit > 0, "Step limit must be positive.")
    versions = runtime_versions()
    require(importlib.metadata.version("scipy") == "1.17.0", "Use pinned scipy==1.17.0 for matching.")
    require(device_name != "cuda" or torch.cuda.is_available(), "CUDA is unavailable.")
    device = torch.device(device_name)
    torch.set_num_threads(min(4, os.cpu_count() or 1))
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    torch.backends.cudnn.benchmark = False
    random.seed(42)
    np.random.seed(42)
    torch.manual_seed(42)
    feature_root, root = repo / BASE / feature_run, repo / BASE / run_name
    require(feature_root != root and feature_root.is_dir(), "Build this arm's features first.")
    verify_ignored_assets(repo, [f"{BASE}/{run_name}/{n}" for n in
                                 ("identity.json", "latest.json", "run.lock", "checkpoints/checkpoint-000001/training.pt")])
    with ExitStack() as stack:
        stack.enter_context(run_lock(feature_root))
        stack.enter_context(run_lock(root))
        print("Verifying features and pinned backbone...", flush=True)
        feature_identity, manifest = v1_features.load(feature_root, arm)
        v1_assets.verify(repo, arm)
        declared = is_declared(effective_batch, feature_identity, frozen_bundle(repo))
        require(declared or limit is not None, "A full run needs the declared batch and all of fit and dev_select.")
        records, shards = fit_samples(feature_root, manifest)
        epochs = [sample_epoch(records, e)["global_fit_window_indices"] for e in range(1, 4)]
        sizes = list(map(len, epochs))
        total_steps = sum(math.ceil(n / effective_batch) for n in sizes)
        cuda = device_name == "cuda"
        identity = {"arm": arm, "declared_run": declared, "experiment_sha256": canonical_sha256(CONFIG),
                    "policy": {**POLICY, "effective_batch": effective_batch}, "decoder_policy": DECODE_POLICY,
                    "sampling_policy": SAMPLING_POLICY, "feature_identity_sha256": canonical_sha256(feature_identity),
                    "feature_manifest_sha256": canonical_sha256(manifest),
                    "epoch_lists_sha256": hashlib.sha256(json.dumps(epochs).encode()).hexdigest(),
                    "runtime": versions, "device": device_name,
                    "device_name": torch.cuda.get_device_name(0) if cuda else "CPU",
                    "device_capability": list(torch.cuda.get_device_capability(0)) if cuda else None,
                    "batch_size": batch_size, "gradient_accumulation": effective_batch // batch_size,
                    "eval_batch_size": eval_batch_size, "precision": "fp16_autocast" if cuda else "fp32",
                    "attention": CONFIG["arms"][arm]["attention"].split(",")[0],
                    "total_optimizer_steps": total_steps, "epoch_sizes": sizes,
                    "bitwise_cuda_reproducibility_claimed": False, "code_sha256": code_sha256(*CODE)}
        run_sha = canonical_sha256(identity)
        has_saved = (root / "latest.json").exists()
        require(not has_saved or resume, "Saved training exists. Add --resume; never overwrite it.")
        require(not resume or has_saved, "No complete checkpoint to resume.")
        atomic_json(root / "identity.json", identity)
        model = v1_assets.initialize(repo, arm).to(device)
        optimizer = make_optimizer(model)
        scaler = torch.amp.GradScaler("cuda", enabled=cuda, init_scale=256.0)
        progress = (checkpoints.restore(root, run_sha, model, optimizer, scaler, execution_sha=run_sha)
                    if has_saved else initial_progress())
        check_progress(progress, sizes, effective_batch)
        print(f"Arm {arm} on {identity['device_name']}; microbatch {batch_size}; effective batch {effective_batch}; "
              f"maximum {total_steps} optimizer steps", flush=True)

        def save(evaluation=None, new_best=False):
            return checkpoints.save(root, run_sha, model, optimizer, scaler, progress, evaluation, new_best,
                                    execution_sha=run_sha)

        starting_step, saved_step = progress["global_step"], progress["global_step"] if has_saved else -1
        last_save, steps, dataset, dataset_epoch = time.monotonic(), [], None, None
        try:
            while not progress["completed"]:
                epoch = progress["epoch"]
                if progress["offset"] == sizes[epoch]:
                    progress = save()
                    print(f"Evaluating ALL dev_select questions after epoch {epoch + 1}...", flush=True)
                    evaluation = evaluate(model, feature_root, device, eval_batch_size)
                    improved = record_evaluation(progress, evaluation, sizes[epoch])
                    progress = save(evaluation, improved)
                    saved_step, last_save = progress["global_step"], time.monotonic()
                    print(f"Epoch {epoch + 1}: macro anchored-span F1 {evaluation['selection']['macro_f1']:.6f}; "
                          f"new best: {improved}", flush=True)
                    continue
                if limit is not None and progress["global_step"] - starting_step >= limit:
                    break
                if dataset_epoch != epoch:
                    if dataset is not None:
                        dataset.close()
                    dataset, dataset_epoch = FitWindowDataset(feature_root, shards, epochs[epoch]), epoch
                started = time.perf_counter()
                start, stop = progress["offset"], min(progress["offset"] + effective_batch, len(dataset))
                batches = [collate_windows([dataset[i] for i in range(left, min(left + batch_size, stop))])
                           for left in range(start, stop, batch_size)]
                rate = learning_rate(progress["global_step"], total_steps)
                for group in optimizer.param_groups:
                    group["lr"] = rate
                result = optimizer_update(model, optimizer, scaler, batches, device)
                # Counters advance only after a successful optimizer update.
                progress["offset"] = stop
                progress["global_step"] += 1
                progress["examples_seen"] += stop - start
                progress["epoch_loss_sum"] += result["mean_loss"] * (stop - start)
                steps.append({**result, "learning_rate": rate, "seconds": time.perf_counter() - started})
                if len(steps) <= 10 or progress["global_step"] % 10 == 0:
                    print(f"Step {progress['global_step']}/{total_steps}; loss {result['mean_loss']:.6f}; "
                          f"scale {result['loss_scale']:g}; retries {result['amp_overflow_retries']}", flush=True)
                if (progress["global_step"] % POLICY["checkpoint_steps"] == 0
                        or time.monotonic() - last_save >= POLICY["checkpoint_seconds"]):
                    progress = save()
                    saved_step, last_save = progress["global_step"], time.monotonic()
            if progress["global_step"] != saved_step:
                progress = save()
            check_progress(progress, sizes, effective_batch)
        finally:
            if dataset is not None:
                dataset.close()
        print(f"Saved step {progress['global_step']}/{total_steps}; complete: {progress['completed']}; "
              f"best checkpoint: {progress['best_checkpoint']}", flush=True)
        return progress, steps


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=("A", "B"), required=True)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    parser.add_argument("--batch-size", type=int, default=2)
    parser.add_argument("--eval-batch-size", type=int, default=4)
    parser.add_argument("--feature-run")
    parser.add_argument("--run-name")
    parser.add_argument("--resume", action="store_true")
    limit = parser.add_mutually_exclusive_group()
    limit.add_argument("--max-new-steps", type=int, default=2)
    limit.add_argument("--full", action="store_true")
    args = parser.parse_args()
    arm = args.arm.lower()
    run(REPO, args.arm, args.feature_run or f"features_v1_arm_{arm}", args.run_name or f"training_v1_arm_{arm}",
        args.device, args.batch_size, args.eval_batch_size, args.resume, None if args.full else args.max_new_steps)


if __name__ == "__main__":
    main()
