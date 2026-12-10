"""Calibration, the dev_policy measurement and the official test for model v1.

Run (each phase is one committed Kaggle version):
  python ml/v1/v1_evaluate.py phase1 --zip <bundle zip> --work <folder>
  python ml/v1/v1_evaluate.py phase2 --zip <bundle zip> --work <folder> --frozen <phase1_frozen.json> --frozen-sha256 <hex>
Phase 1 measures dev_cal (calibration, v0's method and gate) and dev_policy (v0's candidate-only
policy) and ends with a frozen record. Phase 2 refuses to start unless it holds the SHA-256 of that
record, the same bundle and the same code, and then reads the official test once.
Every question's result is saved, so that a stopped run finishes the same run. --limit N is for a
local smoke run: it stops after N new questions in a partition and never writes a frozen record.
"""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
from types import SimpleNamespace
import time
import zipfile

from v1_common import CONFIG, REPO, canonical_sha256, code_sha256, frozen_bundle, read_json, require

from clauseanchor_core import AnalysisContext, from_dict, text_digest, to_dict, validate_result
from clauseanchor_core.artifacts_v1 import verify_bundle
from cuad_calibration import assess
from cuad_development import aggregate, interval_iou, match_counts
from cuad_final_evaluation import anchored, prepare_tasks
from prepare_cuad_baseline import verify_file
from run_cuad_baseline import run_lock

ZIP_SHA256 = "5c5f4f6e77ac1125536eaa8cde1688c650b03112b4d77ae6551d4e2fbbdf46c0"
MANIFEST_SHA256 = "76e6611fcb9b6c3b35fed67c59c0354dfcaaee5d9137eb81c871ec3fbf82c032"
SELECTION_SHA256 = "b0b37389826072da56db3a278e2904af28b672ca76f478fbc1267ec88c365a30"  # the dev_select score report
CALIBRATION, POLICY = "ml/configs/cuad_calibration_v1.json", "ml/configs/cuad_candidate_policy_v1.json"
FINAL, FAMILIES = "ml/configs/cuad_final_evaluation_v1.json", "ml/configs/cuad_family_manifest.json"
FINAL_SHA256 = "49dcbe415aa08384e238bfc4737edd1375d9154e3f95ebb713630c5db2bdeea9"  # v0's pin
BASELINE = "ml/configs/cuad_baseline_source.json"
IST = timezone(timedelta(hours=5, minutes=30))
BASE_WARNINGS = ["experimental_candidate_only_unvalidated", "bounded_candidate_generation_not_exhaustive",
                 "rules_and_retrieval_not_run"]
FROZEN_FORMAT = "clauseanchor-v1-phase1-frozen"


def now_ist():
    return datetime.now(IST)


def deadline(name):
    return datetime.fromisoformat(CONFIG["deadlines_ist"][name])


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, sort_keys=True), encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def file_sha256(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def code_hashes():
    """Every Python file of the pipeline: the scripts v0's chain uses, the core, and ml/v1."""
    names = sorted(p.relative_to(REPO).as_posix() for folder in ("ml/scripts", "ml/clauseanchor_core", "ml/v1")
                   for p in (REPO / folder).glob("*.py"))
    return code_sha256(*names)


def unpack(zip_path, folder):
    """The trained bundle, checked against the two hashes of the Kaggle run. Returns its prompts."""
    require(file_sha256(zip_path) == ZIP_SHA256, "This zip is not the arm A training run's bundle.")
    folder = Path(folder)
    if not folder.exists():
        with zipfile.ZipFile(zip_path) as archive:
            names = archive.namelist()
            require(all("/" not in n and "\\" not in n and not n.startswith(".") for n in names), "Unexpected path in the zip.")
            archive.extractall(folder)
    return verify_bundle(folder, MANIFEST_SHA256)[2]


def make_task(group, paragraph, question):
    text, digest = paragraph["context"], text_digest(paragraph["context"])
    gold = [{"start": a["start"], "end": a["end"], "text": a["text"]} for a in question["answers"]]
    require(all(type(g["start"]) is int and 0 <= g["start"] < g["end"] <= len(text)
                and text[g["start"]:g["end"]] == g["text"] for g in gold), "Gold source slice differs.")
    body = {"question_id": question["question_id"], "category_id": question["category_id"],
            "group_id": group["group_id"], "family_id": group["family_id"], "source_sha256": digest, "gold": gold}
    return {**body, "context": text, "doc_id": canonical_sha256([group["group_id"], digest]),
            "task_sha256": canonical_sha256(body)}


def dev_tasks(name, prompts):
    groups = frozen_bundle()[name + ".json"]["groups"]
    tasks = []
    for group in groups:
        require(group["official_split"] == "train", "Official test text cannot enter a development partition.")
        for paragraph in group["paragraphs"]:
            for question in paragraph["questions"]:
                require(prompts.get(question["category_id"]) == question["question"],
                        "A question differs from the bundle's prompt.")
                tasks.append(make_task(group, paragraph, question))
    require(len({t["question_id"] for t in tasks}) == len(tasks) > 0, "Duplicate or empty question set.")
    return tasks


class _NoTokens:
    """prepare_tasks counts v0's windows with a tokenizer; v1 counts its own, so these figures are dropped."""

    def context(self, text):
        return SimpleNamespace(ids=[0]), None

    def question(self, text):
        return SimpleNamespace(ids=[0]), 1


def test_tasks(prompts):
    final = read_json(REPO / FINAL)
    families = read_json(REPO / FAMILIES)
    require(canonical_sha256(final) == FINAL_SHA256 and canonical_sha256(families) == final["family_manifest_sha256"],
            "The test declaration or the family manifest differs from v0's.")
    spec = read_json(REPO / BASELINE)["official_test"]
    verify_file(REPO / spec["path"], spec)
    tasks, coverage = prepare_tasks(read_json(REPO / spec["path"]), families,
                                    [{"question": q, "category_id": c} for c, q in prompts.items()], _NoTokens(), final)
    for task in tasks:
        for key in ("original_question_tokens", "windows_total", "task_sha256"):
            del task[key]
        task["task_sha256"] = canonical_sha256({k: v for k, v in task.items() if k != "context"})
    return tasks, {k: v for k, v in coverage.items() if "window" not in k}


# ---- what one model call returns, and the check of each saved record ----

def check_analysis(result, task):
    """The deployed analyzer's output for one category: the frozen candidate-only contract."""
    core = from_dict(result)
    validate_result(core, task["context"])
    require(core.mode == "real" and core.artifact_manifest_sha256 == MANIFEST_SHA256
            and core.doc_id == task["doc_id"] and len(core.categories) == 1, "Analyzer result source or identity differs.")
    c = core.categories[0]
    require(c.category_id == task["category_id"] and c.status == "abstained" and c.decision_confidence is None
            and c.windows_done == c.windows_total > 0, "The analyzer must process every window and abstain.")
    boundary = f"boundary_review:{c.category_id}"
    issues = [w for w in core.warnings if w not in BASE_WARNINGS]
    require(all(w == boundary for w in issues) and all(w in core.warnings for w in BASE_WARNINGS)
            and c.search_complete == (not issues)
            and c.reason_code == ("unvalidated_model" if c.search_complete else "processing_incomplete_unvalidated"),
            "Analyzer completeness or reasons differ.")
    intervals = []
    for f in c.clauses:
        require(f.status == "review_candidate" and f.confidence is None and f.confidence_band == f.calibration_scope == "unvalidated"
                and f.origin == "model" and not f.rule_flags and not f.passages and f.retrieval_status == "not_run"
                and f.id == canonical_sha256([core.text_sha256, core.doc_id, c.category_id, f.span.start, f.span.end]),
                "The frozen candidate-only contract changed.")
        intervals.append((f.span.start, f.span.end))
    intervals.sort()
    require(all(a[1] <= b[0] for a, b in zip(intervals, intervals[1:])), "Overlapping candidates.")


def check_raw(result, task):
    """A calibration question: the shown candidates with their margins, which the contract does not carry."""
    require(set(result) == {"windows", "selected"} and type(result["windows"]) is int and result["windows"] > 0,
            "Invalid raw result.")
    spans = []
    for c in result["selected"]:
        require(set(c) == {"start", "end", "margin", "boundary_review"} and type(c["start"]) is int
                and type(c["end"]) is int and 0 <= c["start"] < c["end"] <= len(task["context"])
                and type(c["margin"]) is float and c["margin"] > 0 and type(c["boundary_review"]) is bool,
                "Invalid raw candidate.")
        spans.append((c["start"], c["end"]))
    spans.sort()
    require(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), "Overlapping raw candidates.")


def check_record(record, task, run_sha, check):
    require(set(record) == {"payload", "payload_sha256"}, "Invalid record envelope.")
    body = record["payload"]
    require(set(body) == {"question_id", "task_sha256", "run_sha256", "result"}
            and record["payload_sha256"] == canonical_sha256(body) and body["question_id"] == task["question_id"]
            and body["task_sha256"] == task["task_sha256"] and body["run_sha256"] == run_sha,
            "Record binding or checksum differs.")
    check(body["result"], task)
    return body["result"]


def collect(folder, tasks, run_sha, produce, check, limit=None):
    """Saves one record a question. Saved records are all checked before any new model call."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    paths = [folder / f"{i:06d}.json" for i in range(len(tasks))]
    require({p.name for p in folder.glob("*.json")} <= {p.name for p in paths}, "Foreign records in the folder.")
    for task, path in zip(tasks, paths):
        if path.exists():
            check_record(read_json(path), task, run_sha, check)
    new = 0
    started = time.time()
    for task, path in zip(tasks, paths):
        if path.exists() or (limit is not None and new >= limit):
            continue
        body = {"question_id": task["question_id"], "task_sha256": task["task_sha256"], "run_sha256": run_sha,
                "result": produce(task)}
        record = {"payload": body, "payload_sha256": canonical_sha256(body)}
        check_record(record, task, run_sha, check)
        write_json(path, record)
        new += 1
        if new % 25 == 0:
            have = sum(p.exists() for p in paths)
            print(f"  {have}/{len(tasks)} questions, {new} new, {(time.time() - started) / 3600:.2f} h", flush=True)
    results = [check_record(read_json(p), t, run_sha, check) for t, p in zip(tasks, paths) if p.exists()]
    return len(results) == len(tasks), results


def analysis_producer(analyzer):
    def produce(task):
        return to_dict(analyzer.analyze(task["context"], doc_id=task["doc_id"], text_sha256=task["source_sha256"],
                                        category_ids=(task["category_id"],), context=AnalysisContext()))
    return produce


def raw_selected(analyzer, text, category):
    """What analyzer_v1._analyze selects for one category, with the margins it drops. Undecorated text only."""
    import numpy as np
    from clauseanchor_core._inference_v1 import disjoint_candidates, window_candidates

    tokenizer, question = analyzer._tokenizer, analyzer._questions[category]
    raw, offsets = tokenizer.context(text)
    n = tokenizer.window_count(raw, question)
    windows, candidates, done = iter(tokenizer.windows(raw, offsets, question)), [], 0
    while done < n:
        rows = list(islice(windows, min(analyzer.batch_size, n - done)))
        require(bool(rows), "Tokenizer returned fewer windows than planned.")
        starts, ends = analyzer._backend.predict([r[1] for r in rows])
        for j, (_, window, _) in enumerate(rows):
            sequence = np.array([-1 if s is None else s for s in window.sequence_ids])
            candidates.extend(window_candidates(starts[j], ends[j], sequence, np.asarray(window.offsets), text,
                                                done + j, done + j > 0, done + j < n - 1))
        done += len(rows)
    return [{k: c[k] for k in ("start", "end", "margin", "boundary_review")}
            for c in disjoint_candidates(candidates)], n


def raw_producer(analyzer):
    def produce(task):
        selected, windows = raw_selected(analyzer, task["context"], task["category_id"])
        return {"windows": windows, "selected": [{**c, "margin": float(c["margin"])} for c in selected]}
    return produce


def parity(analyzer, task):
    """The raw path must select the very candidates the deployed analyzer shows."""
    selected, _ = raw_selected(analyzer, task["context"], task["category_id"])
    shown = analysis_producer(analyzer)(task)["categories"][0]["clauses"]
    require(sorted((c["start"], c["end"]) for c in selected) == sorted((f["span"]["start"], f["span"]["end"]) for f in shown),
            "The raw candidate path differs from the analyzer.")


def prepare_device(device):
    import torch
    torch.manual_seed(20261029)
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False


def make_analyzer(bundle, device):
    from clauseanchor_core.analyzer_v1 import CandidateOnlyAnalyzerV1
    prepare_device(device)
    return CandidateOnlyAnalyzerV1(bundle, expected_manifest_sha256=MANIFEST_SHA256, device=device,
                                   batch_size=1, max_windows_per_category=None)


# ---- the measurements ----

def calibrate(tasks, results, in_time):
    """v0's assessment on dev_cal: unchanged method and gate. Confidence stays null whatever it says."""
    config = read_json(REPO / CALIBRATION)
    expected = CONFIG["calibration"]
    require(canonical_sha256(config["method"]) == expected["method_canonical_sha256"]
            and canonical_sha256(config["reliability"]) == expected["reliability_canonical_sha256"],
            "The calibration method or gate differs from the declaration.")
    rows, counts, eligible = [], [], []
    excluded = skipped = 0
    for task, result in zip(tasks, results):
        selected = result["selected"]
        blocked = any(c["boundary_review"] for c in selected)
        gold = sorted({(g["start"], g["end"]) for g in task["gold"]})
        counts.append({"category_id": task["category_id"], "counts": match_counts(selected, task["gold"])})
        eligible.append({"category_id": task["category_id"], "counts": match_counts([] if blocked else selected, task["gold"])})
        skipped += blocked
        if blocked:
            excluded += len(selected)
            continue
        for c in selected:
            overlap = max((interval_iou((c["start"], c["end"]), g) for g in gold), default=0.0)
            rows.append({"question_id": task["question_id"], "group_id": task["group_id"], "family_id": task["family_id"],
                         "category_id": task["category_id"], "start": c["start"], "end": c["end"], "margin": c["margin"],
                         "label": int(overlap >= 0.5), "maximum_gold_iou": overlap})
    assessment, oof = assess(rows, [t["family_id"] for t in tasks], {t["category_id"] for t in tasks}, config, in_time)
    return {"assessment": assessment, "oof_predictions": oof,
            "extraction": {"all_selected_anchored": aggregate(counts, "counts"),
                           "eligible_anchored_all_gold_denominator": aggregate(eligible, "counts"),
                           "excluded_candidates_boundary_review": excluded, "excluded_questions": skipped,
                           "zero_candidate_questions": sum(not r["selected"] for r in results),
                           "questions": len(tasks), "eligible_candidates": len(rows)}}


def measure(tasks, results):
    """v0's candidate-only policy on dev_policy: review candidates, null confidence, nothing accepted, no absence."""
    policy = read_json(REPO / POLICY)
    require(canonical_sha256(policy) == read_json(REPO / FINAL)["policy_config_sha256"], "The policy declaration differs.")
    return anchored(tasks, results, policy)


def score_test(tasks, results):
    policy = read_json(REPO / POLICY)
    rest = [i for i, t in enumerate(tasks) if t["in_sensitivity"]]
    return {"full_official_test": {"documents": len({t["group_id"] for t in tasks}), "questions": len(tasks),
                                   "frozen_candidate_pipeline_anchored": anchored(tasks, results, policy)},
            "known_overlap_sensitivity": {"documents": len({tasks[i]["group_id"] for i in rest}), "questions": len(rest),
                                          "frozen_candidate_pipeline_anchored": anchored(
                                              [tasks[i] for i in rest], [results[i] for i in rest], policy)}}


def run_identity(partition, kind):
    return canonical_sha256({"bundle_manifest_sha256": MANIFEST_SHA256, "partition": partition, "kind": kind,
                             "experiment_sha256": canonical_sha256(CONFIG), "code_sha256_lf": code_hashes()})


def zip_records(work, names, target):
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in names:
            for path in sorted((Path(work) / name).glob("*.json")):
                archive.write(path, f"{name}/{path.name}")


def record_digest(work, name, count):
    return canonical_sha256([read_json(Path(work) / name / f"{i:06d}.json")["payload_sha256"] for i in range(count)])


def phase1(bundle, prompts, work, device, limit=None, output=None):
    work, output = Path(work), Path(output or work)
    calibration_tasks, policy_tasks = dev_tasks("dev_cal", prompts), dev_tasks("dev_policy", prompts)
    require(not {t["family_id"] for t in calibration_tasks} & {t["family_id"] for t in policy_tasks},
            "Calibration and policy share a family.")
    analyzer = make_analyzer(bundle, device)
    parity(analyzer, calibration_tasks[0])
    done, raws = collect(work / "dev_cal", calibration_tasks, run_identity("dev_cal", "raw"),
                         raw_producer(analyzer), check_raw, limit)
    if not done:
        print(f"dev_cal is not complete: stopped after a limit of {limit} new questions.", flush=True)
        return None
    cal_done_at = now_ist()
    calibration = calibrate(calibration_tasks, raws, cal_done_at <= deadline("calibration"))
    print(f"Calibration: {calibration['assessment']['status']}; failed checks {calibration['assessment']['failed_checks']}", flush=True)
    done, results = collect(work / "dev_policy", policy_tasks, run_identity("dev_policy", "analysis"),
                            analysis_producer(analyzer), check_analysis, limit)
    if not done:
        print(f"dev_policy is not complete: stopped after a limit of {limit} new questions.", flush=True)
        return None
    if limit is not None:
        print("A smoke run (--limit) ends here: it writes no report and no frozen record.", flush=True)
        return None
    pol_done_at = now_ist()
    policy = measure(policy_tasks, results)
    micro = policy["candidate_metrics"]["micro"]
    print(f"Policy: {micro['predicted']} review candidates, tp {micro['tp']}, fp {micro['fp']}, fn {micro['fn']}", flush=True)
    report = {"calibration": calibration, "policy": {"partition": "dev_policy", "decision": "retain_candidate_only",
                                                     "confidence": None, "measurement": policy}}
    write_json(output / "phase1_report.json", report)
    calibration_in_time = cal_done_at <= deadline("calibration")
    frozen = {"format": FROZEN_FORMAT, "bundle_manifest_sha256": MANIFEST_SHA256, "bundle_zip_sha256": ZIP_SHA256,
              "selection_score_sha256": SELECTION_SHA256, "experiment_sha256": canonical_sha256(CONFIG),
              "code_sha256_lf": code_hashes(),
              "calibration": {"status": calibration["assessment"]["status"] if calibration_in_time else "not_assessed_deadline_missed",
                              "failed_checks": calibration["assessment"]["failed_checks"],
                              "completed_at_ist": cal_done_at.isoformat(), "completed_by_deadline": calibration_in_time,
                              "confidence": None, "runtime_activation": False},
              "policy": {"decision": "retain_candidate_only", "confidence": None, "accepted_findings": False,
                         "absence": False, "completed_at_ist": pol_done_at.isoformat(),
                         "completed_by_deadline": pol_done_at <= deadline("operating_policy")},
              "report_sha256": canonical_sha256(report),
              "records": {"dev_cal": record_digest(work, "dev_cal", len(calibration_tasks)),
                          "dev_policy": record_digest(work, "dev_policy", len(policy_tasks))},
              "coverage": {"dev_cal_questions": len(calibration_tasks), "dev_policy_questions": len(policy_tasks)}}
    path = output / "phase1_frozen.json"
    path.write_text(json.dumps(frozen, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    zip_records(work, ("dev_cal", "dev_policy"), output / "phase1_records.zip")
    print(f"Frozen record SHA-256: {file_sha256(path)}", flush=True)
    return frozen


def check_frozen(path, expected_sha256):
    """Phase 2 starts only from the record the operator pinned, for this bundle, config and code.

    The record must also be whole: its fields as phase 1 writes them, and the phase 1 report beside it.
    """
    path = Path(path)
    require(isinstance(expected_sha256, str) and len(expected_sha256) == 64
            and all(c in "0123456789abcdef" for c in expected_sha256), "Put phase 1's frozen record SHA-256 in the first code cell.")
    require(file_sha256(path) == expected_sha256, "The frozen record is not the one that was pinned.")
    frozen = read_json(path)
    require(frozen["format"] == FROZEN_FORMAT and frozen["bundle_manifest_sha256"] == MANIFEST_SHA256
            and frozen["bundle_zip_sha256"] == ZIP_SHA256 and frozen["experiment_sha256"] == canonical_sha256(CONFIG)
            and frozen["selection_score_sha256"] == SELECTION_SHA256,
            "The frozen record is for another bundle or declaration.")
    require(frozen["code_sha256_lf"] == code_hashes(), "The code differs from the code that was frozen.")
    calibration, policy = frozen["calibration"], frozen["policy"]
    digests = [frozen["report_sha256"], *frozen["records"].values()]
    require(set(frozen) == {"format", "bundle_manifest_sha256", "bundle_zip_sha256", "selection_score_sha256",
                            "experiment_sha256", "code_sha256_lf", "calibration", "policy", "report_sha256", "records",
                            "coverage"}
            and set(frozen["records"]) == {"dev_cal", "dev_policy"}
            and all(isinstance(d, str) and len(d) == 64 and all(c in "0123456789abcdef" for c in d) for d in digests)
            and set(frozen["coverage"]) == {"dev_cal_questions", "dev_policy_questions"}
            and all(type(n) is int and n > 0 for n in frozen["coverage"].values())
            and isinstance(calibration["status"], str) and calibration["confidence"] is None
            and calibration["runtime_activation"] is False and type(calibration["completed_by_deadline"]) is bool
            and policy["decision"] == "retain_candidate_only" and policy["confidence"] is None
            and policy["accepted_findings"] is False and policy["absence"] is False
            and type(policy["completed_by_deadline"]) is bool, "The frozen record is not a finished phase 1 record.")
    report = read_json(path.parent / "phase1_report.json")
    require(canonical_sha256(report) == frozen["report_sha256"]
            and len(report["policy"]["measurement"]["per_question"]) == frozen["coverage"]["dev_policy_questions"]
            and report["calibration"]["extraction"]["questions"] == frozen["coverage"]["dev_cal_questions"],
            "The phase 1 report beside the frozen record is not the one it froze.")
    return frozen


def phase2(bundle, prompts, work, device, frozen_path, frozen_sha256, limit=None, output=None, check_only=False):
    work, output = Path(work), Path(output or work)
    check_frozen(frozen_path, frozen_sha256)
    if check_only:
        print("The frozen record, the bundle and the code are as phase 1 froze them. The test was not read.", flush=True)
        return None
    # A missed deadline means no v1 ships under the declaration, so a late resume is refused too.
    require(now_ist() <= deadline("official_test"),
            "The official test deadline has passed. A new date needs a dated amendment made before any test access.")
    tasks, coverage = test_tasks(prompts)
    identity = run_identity("test", "analysis")
    folder = work / "test"
    analyzer = make_analyzer(bundle, device)
    done, results = collect(folder, tasks, identity, analysis_producer(analyzer), check_analysis, limit)
    if not done:
        print(f"The test is not complete: stopped after a limit of {limit} new questions. Run again to finish the same run.", flush=True)
        return None
    finished = now_ist()
    scores = score_test(tasks, results)
    report = {"status": "official_test_complete" if finished <= deadline("official_test") else "completed_after_deadline",
              "completed_at_ist": finished.isoformat(), "completed_by_deadline": finished <= deadline("official_test"),
              "phase1_frozen_sha256": frozen_sha256, "bundle_manifest_sha256": MANIFEST_SHA256, "identity_sha256": identity,
              "coverage": coverage, "records": record_digest(work, "test", len(tasks)),
              "v0_cut_categories": [q["category_id"] for q in CONFIG["questions"] if q["roberta_tokens"] > 64],
              "authors_reference_path_run": False, "results": scores,
              "limitations": ["The same text was read once for v0; this is a second look at the same set, not a fresh confirmation.",
                              "Confidence is null and nothing is accepted: these are review candidates.",
                              "Per-category figures are descriptive and gate nothing."]}
    write_json(output / "phase2_report.json", report)
    zip_records(work, ("test",), output / "phase2_records.zip")
    micro = scores["full_official_test"]["frozen_candidate_pipeline_anchored"]["candidate_metrics"]["micro"]
    print(f"Full test: tp {micro['tp']}, fp {micro['fp']}, fn {micro['fn']}", flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("phase1", "phase2"))
    parser.add_argument("--zip", required=True)
    parser.add_argument("--work", required=True, help="the per-question records go here")
    parser.add_argument("--scratch", help="where the bundle is unpacked; default is a folder beside --work")
    parser.add_argument("--output", help="where the report files go; default is --work")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    parser.add_argument("--limit", type=int, help="smoke run: at most N new questions a partition, no frozen record")
    parser.add_argument("--frozen")
    parser.add_argument("--frozen-sha256")
    parser.add_argument("--check-only", action="store_true", help="phase 2: check the frozen record and stop")
    args = parser.parse_args()
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    bundle = Path(args.scratch) if args.scratch else work.with_name(work.name + "_bundle")
    prompts = unpack(args.zip, bundle)
    with run_lock(work):  # one runner at a time on a records folder
        if args.phase == "phase1":
            phase1(bundle, prompts, work, args.device, args.limit, args.output)
        else:
            require(args.frozen and args.frozen_sha256, "Phase 2 needs --frozen and --frozen-sha256.")
            phase2(bundle, prompts, work, args.device, args.frozen, args.frozen_sha256, args.limit, args.output,
                   args.check_only)


if __name__ == "__main__":
    main()
