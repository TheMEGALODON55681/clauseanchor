"""The 5-D3 smoke of one arm: ten updates at effective batch 2, split by a resume.

Run: python ml/v1/v1_smoke.py --arm B --device cuda
Three small fit documents and 20 questions of one small dev_select document.
Features, training, checkpoint, resume, both evaluations, export, and a CPU load
of the bundle whose candidates must equal the ones scored from the features.
It checks software only: the figures say nothing about either arm's quality.
"""

import argparse
from copy import deepcopy
import resource
import time

from v1_common import BASE, REPO, characters, frozen_bundle, require

import torch

from cuad_development import evaluate
from run_cuad_baseline import atomic_json
from clauseanchor_core import AnalysisContext, text_digest
from clauseanchor_core.analyzer_v1 import CandidateOnlyAnalyzerV1
import v1_export
import v1_features
import v1_score
import v1_train


def smoke_groups(frozen):
    def smallest(split):
        return sorted(frozen[split + ".json"]["groups"], key=lambda g: (characters(g), g["group_id"]))

    dev = deepcopy(smallest("dev_select")[0])
    require(len(dev["paragraphs"]) == 1, "Expected one paragraph in the smoke document.")
    dev["paragraphs"][0]["questions"] = dev["paragraphs"][0]["questions"][:20]
    return {"fit": smallest("fit")[:3], "dev_select": [dev]}


def run(repo, arm, device_name):
    started = time.perf_counter()
    lower = arm.lower()
    feature_run, run_name = f"smoke_v1_features_{lower}", f"smoke_v1_training_{lower}"
    frozen = frozen_bundle(repo)
    groups = smoke_groups(frozen)
    feature_root = v1_features.build(repo, arm, feature_run, groups, frozen)
    options = {"device_name": device_name, "batch_size": 2, "effective_batch": 2, "limit": 5}
    _, first = v1_train.run(repo, arm, feature_run, run_name, **options)
    progress, second = v1_train.run(repo, arm, feature_run, run_name, resume=True, **options)
    require(progress["global_step"] == 10 and progress["examples_seen"] == 20, "Expected ten updates of two windows.")
    steps = first + second
    peak_gpu = torch.cuda.max_memory_allocated() if device_name == "cuda" else None

    device = torch.device(device_name)
    _, manifest = v1_features.load(feature_root, arm)
    model, _ = v1_export.load_trained(repo, arm, run_name, latest=True)
    training_eval = evaluate(model.to(device), feature_root, device, 4)
    require(training_eval["questions"] == 20, "Expected the 20-question dev subset.")
    model.to("cpu")

    target = f"smoke_v1_{lower}"
    digest = v1_export.export(repo, arm, run_name, target, latest=True)
    analyzer = CandidateOnlyAnalyzerV1(repo / "models" / target, expected_manifest_sha256=digest)
    paragraph = groups["dev_select"][0]["paragraphs"][0]
    text, questions = paragraph["context"], paragraph["questions"]
    categories = [q["category_id"] for q in questions]
    require(all(analyzer._questions[q["category_id"]] == q["question"] for q in questions),
            "The catalogue's question text differs from the training question text.")
    clock = time.perf_counter()
    result = analyzer.analyze(text, doc_id="smoke", text_sha256=text_digest(text), category_ids=categories,
                              context=AnalysisContext())
    analyze_seconds = time.perf_counter() - clock
    # The same weights on the same device, once from saved features and once from text.
    scored = v1_score.score(analyzer._backend.model, feature_root, manifest, torch.device("cpu"), 1)
    expected = {r["category_id"]: sorted(tuple(c[:2]) for c in r["candidates"]) for r in scored["rows"]}
    shown = {c.category_id: sorted((f.span.start, f.span.end) for f in c.clauses) for c in result.categories}
    require(shown == expected, "Analyzer candidates differ from the candidates scored from features.")

    report = {"arm": arm, "device": device_name,
              "device_name": torch.cuda.get_device_name(0) if device_name == "cuda" else "CPU",
              "precision": "fp16_autocast" if device_name == "cuda" else "fp32",
              "updates": progress["global_step"], "resumed_at_step": 5,
              "losses": [s["mean_loss"] for s in steps], "loss_scales": [s["loss_scale"] for s in steps],
              "amp_overflow_retries": sum(s["amp_overflow_retries"] for s in steps),
              "seconds_per_update": [round(s["seconds"], 3) for s in steps],
              "feature_windows": {k: sum(e["summary"]["windows"] for e in v) for k, v in manifest["partitions"].items()},
              "training_eval_macro_f1": training_eval["selection"]["macro_f1"],
              "selection_counts": {k: scored[k] for k in ("tp", "fp", "fn")},
              "bundle_manifest_sha256": digest, "analyzer_categories_matching_features": len(shown),
              "analyzer_cpu_seconds": round(analyze_seconds, 2),
              "peak_process_rss_gib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024**2, 2),
              "peak_gpu_allocated_gib": None if peak_gpu is None else round(peak_gpu / 1024**3, 2),
              "total_seconds": round(time.perf_counter() - started, 1)}
    atomic_json(repo / BASE / f"smoke_v1_report_{lower}.json", report)
    print("SMOKE REPORT", report, flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=("A", "B"), required=True)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    args = parser.parse_args()
    run(REPO, args.arm, args.device)


if __name__ == "__main__":
    main()
