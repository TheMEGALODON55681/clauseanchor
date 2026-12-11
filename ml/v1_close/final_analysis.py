"""5-D5 close: recompute every headline number of v1's evaluation from the saved records, then the declared interval.

Run (CPU, no model, reads the official test's gold once, runs nothing on it):
  python ml/v1_close/final_analysis.py --run-dir data/processed/cuad/kaggle_v1_a --v0-zip <model-v0 zip> --scratch <folder>

It lives outside ml/v1 on purpose: the frozen record pins a hash of every file there.
Any number that does not recompute exactly stops it with an error.
"""

import argparse
from collections import Counter
from fractions import Fraction
import json
from pathlib import Path
import sys
import zipfile

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "ml/v1"))

import numpy as np  # noqa: E402

import v1_evaluate as ev  # noqa: E402
from v1_common import CONFIG, canonical_sha256, require  # noqa: E402
from cuad_development import match_counts  # noqa: E402

PINS = {"phase1_frozen_file": "9605e2808072ad0ce3c70c0fde363699eb86fd055373e85947747fdc2d1365d3",
        "phase1_report_canonical": "3a170f22e6585209499c984eee7d97071aea8126860dcd76e9a5539586cef73d"}
V0_REPORT_PREFIX = "83d670a3"
SHIP_F1 = Fraction(3594, 10817)
SHIP_FP = 6377
SEED, REPLICATES = 20261029, 2000


def load_records(archive, folder, tasks, run_sha, check):
    names = {n for n in archive.namelist() if n.startswith(folder + "/")}
    require(names == {f"{folder}/{i:06d}.json" for i in range(len(tasks))}, f"{folder}: record names differ from the task list.")
    results, payloads = [], []
    for i, task in enumerate(tasks):
        record = json.loads(archive.read(f"{folder}/{i:06d}.json"))
        results.append(ev.check_record(record, task, run_sha, check))
        payloads.append(record["payload_sha256"])
    return results, canonical_sha256(payloads)


def same(label, mine, theirs):
    require(canonical_sha256(mine) == canonical_sha256(theirs), f"{label} does not recompute exactly.")


def f1(tp, fp, fn):
    return 2 * tp / (2 * tp + fp + fn)


def closeness(a, b, path=""):
    """Largest relative difference between two JSON trees. Structure, strings and integers must match exactly."""
    if isinstance(a, dict):
        require(a.keys() == b.keys(), f"{path}: keys differ.")
        return max([closeness(a[k], b[k], f"{path}/{k}") for k in a], default=0.0)
    if isinstance(a, list):
        require(len(a) == len(b), f"{path}: lengths differ.")
        return max([closeness(x, y, f"{path}[{i}]") for i, (x, y) in enumerate(zip(a, b))], default=0.0)
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) / max(abs(a), abs(b), 1e-300) if a != b else 0.0
    require(a == b and type(a) is type(b), f"{path}: {a!r} differs from {b!r}.")
    return 0.0


def family_table(per_family):
    return {r["family_id"]: r["counts"] for r in per_family}


def bootstrap_difference(v1_families, v0_families):
    """Same draw for both models: 99 families, 2,000 resamples, the seed and generator v0's own bootstrap uses."""
    names = sorted(v1_families)
    require(names == sorted(v0_families) and len(names) == 99, "The two reports do not share the same 99 families.")
    def pick(table):
        return np.array([[table[n]["tp"], table[n]["fp"], table[n]["fn"]] for n in names], dtype=float)

    a, b = pick(v1_families), pick(v0_families)
    rng = np.random.default_rng(SEED)
    diffs, v1s, v0s = [], [], []
    for _ in range(REPLICATES):
        index = rng.integers(0, len(names), len(names))
        x, y = f1(*a[index].sum(axis=0)), f1(*b[index].sum(axis=0))
        v1s.append(x), v0s.append(y), diffs.append(x - y)
    def q(v):
        return [float(np.quantile(v, .025)), float(np.quantile(v, .975))]

    return {"families": len(names), "replicates": REPLICATES, "seed": SEED, "difference_interval": q(diffs),
            "v1_interval": q(v1s), "v0_interval": q(v0s), "mean_difference": float(np.mean(diffs)),
            "share_of_replicates_v1_above_v0": float(np.mean(np.array(diffs) > 0))}


def reproduce_v0_precision_interval(report_part, families):
    """Self-check of the draw: v0's own reported precision interval must come out of the same loop."""
    names = sorted(families)
    values = np.array([[families[n]["tp"], families[n]["predicted"]] for n in names], dtype=float)
    rng = np.random.default_rng(SEED)
    samples = []
    for _ in range(REPLICATES):
        tp, predicted = values[rng.integers(0, len(names), len(names))].sum(axis=0)
        samples.append(tp / predicted)
    mine = [float(np.quantile(samples, .025)), float(np.quantile(samples, .975))]
    theirs = report_part["candidate_uncertainty"]["intervals"]["precision"]
    require(mine == [theirs["lower"], theirs["upper"]], "The bootstrap draw does not reproduce the reported precision interval.")


def incomplete_cause(v0_part, v1_part, cut):
    def rows(part):
        return {r["question_id"]: r for r in part["per_question"]}
    r0, r1 = rows(v0_part), rows(v1_part)
    require(set(r0) == set(r1), "The two reports cover different questions.")
    issues0 = Counter(i for r in r0.values() for i in set(r["processing_issues"]))
    issues1 = Counter(i for r in r1.values() for i in set(r["processing_issues"]))
    inc0 = {q for q, r in r0.items() if not r["search_complete"]}
    inc1 = {q for q, r in r1.items() if not r["search_complete"]}
    truncated = {q for q, r in r0.items() if "question_truncated_first64" in r["processing_issues"]}
    boundary0 = {q for q, r in r0.items() if "boundary_review" in r["processing_issues"]}
    boundary1 = {q for q, r in r1.items() if "boundary_review" in r["processing_issues"]}
    in_cut = {q for q, r in r0.items() if r["category_id"] in cut}
    return {"v0_incomplete": len(inc0), "v1_incomplete": len(inc1), "v0_issue_counts": dict(issues0),
            "v1_issue_counts": dict(issues1), "v0_truncated": len(truncated), "v0_truncated_in_cut_categories": len(truncated & in_cut),
            "questions_in_cut_categories": len(in_cut), "v0_boundary": len(boundary0), "v1_boundary": len(boundary1),
            "boundary_in_both": len(boundary0 & boundary1), "v0_truncated_and_boundary": len(truncated & boundary0),
            "v0_incomplete_without_truncation": len(inc0 - truncated), "v1_incomplete_only_boundary": inc1 == boundary1,
            "v1_incomplete_that_v0_flagged_boundary": len(inc1 & boundary0),
            "v1_incomplete_in_cut_categories": len(inc1 & in_cut),
            "gold_in_v0_truncated": sum(r0[q]["candidate_counts"]["gold"] for q in truncated)}


def category_changes(v0_part, v1_part, cut):
    out = {}
    for cat in cut:
        a, b = v0_part["candidate_metrics"]["categories"][cat], v1_part["candidate_metrics"]["categories"][cat]
        out[cat] = {"v0": {k: a[k] for k in ("gold", "predicted", "tp", "fp", "fn", "precision", "recall", "f1")},
                    "v1": {k: b[k] for k in ("gold", "predicted", "tp", "fp", "fn", "precision", "recall", "f1")}}
    return out


def dev_select_check(prompts, folder):
    """Phase 0 of the evidence: dev_select's tp/fp/fn from the saved candidates, matched by v0's unchanged match_counts."""
    saved = json.loads((folder / "selection_score.json").read_bytes())
    require(ev.file_sha256(folder / "selection_score.json") == ev.SELECTION_SHA256, "selection_score.json is not the pinned file.")
    tasks = {t["question_id"]: t for t in ev.dev_tasks("dev_select", prompts)}
    require(len(tasks) == len(saved["rows"]) == 1599 and set(tasks) == {r["question_id"] for r in saved["rows"]},
            "dev_select questions differ from the frozen partition.")
    tp = fp = fn = 0
    for row in saved["rows"]:
        shown = [{"start": s, "end": e, "margin": m} for s, e, m in row["candidates"]]
        counts = match_counts(shown, tasks[row["question_id"]]["gold"])
        require(counts == row["counts"], "A saved dev_select count does not recompute.")
        tp, fp, fn = tp + counts["tp"], fp + counts["fp"], fn + counts["fn"]
    require((tp, fp, fn) == (saved["tp"], saved["fp"], saved["fn"]) == (619, 1495, 316), "dev_select totals differ.")
    return {"documents": saved["documents"], "questions": len(tasks), "tp": tp, "fp": fp, "fn": fn, "micro_f1": f1(tp, fp, fn)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--v0-zip", required=True)
    parser.add_argument("--scratch", required=True, help="the trained bundle is unpacked here")
    parser.add_argument("--out", help="default: final_analysis.json in --run-dir")
    args = parser.parse_args()
    run = Path(args.run_dir)
    out = {}

    # 1. Files and pins.
    frozen_sha = ev.file_sha256(run / "phase1_frozen.json")
    require(frozen_sha == PINS["phase1_frozen_file"], "phase1_frozen.json is not the pinned file.")
    p1 = json.loads((run / "phase1_report.json").read_bytes())
    p2 = json.loads((run / "phase2_report.json").read_bytes())
    frozen = ev.check_frozen(run / "phase1_frozen.json", frozen_sha)  # also: bundle, config, code hashes, report beside it
    require(canonical_sha256(p1) == PINS["phase1_report_canonical"] == frozen["report_sha256"], "phase 1 report hash differs.")
    require(p2["phase1_frozen_sha256"] == frozen_sha and p2["status"] == "official_test_complete"
            and p2["bundle_manifest_sha256"] == ev.MANIFEST_SHA256 and p2["completed_by_deadline"] is True
            and p2["authors_reference_path_run"] is False, "phase 2 report header differs.")
    for name in ("run_summary_phase1.json", "run_summary_phase2.json"):
        require(json.loads((run / name).read_bytes())["status"] == "finished", f"{name} is not finished.")
    v0_zip = zipfile.ZipFile(args.v0_zip)
    v0 = json.loads(v0_zip.read("evidence/report.json"))
    require(canonical_sha256(v0).startswith(V0_REPORT_PREFIX) and canonical_sha256(v0) == CONFIG["baseline_v0"]["final_report_canonical_sha256"],
            "v0's report is not the pinned final report.")
    out["files"] = {"phase1_frozen_sha256": frozen_sha, "phase1_report_canonical": canonical_sha256(p1),
                    "phase2_report_canonical": canonical_sha256(p2), "v0_report_canonical": canonical_sha256(v0),
                    "phase1_records_zip_sha256": ev.file_sha256(run / "phase1_records.zip"),
                    "phase2_records_zip_sha256": ev.file_sha256(run / "phase2_records.zip")}

    # 2. The bundle's prompts, then dev_select from the saved candidates.
    prompts = ev.unpack(run / "clauseanchor_candidate_v1_a.zip", args.scratch)
    out["dev_select"] = dev_select_check(prompts, run)

    # 3. Phase 1 from its saved records.
    cal_tasks, pol_tasks = ev.dev_tasks("dev_cal", prompts), ev.dev_tasks("dev_policy", prompts)
    with zipfile.ZipFile(run / "phase1_records.zip") as archive:
        raws, cal_digest = load_records(archive, "dev_cal", cal_tasks, ev.run_identity("dev_cal", "raw"), ev.check_raw)
        results, pol_digest = load_records(archive, "dev_policy", pol_tasks, ev.run_identity("dev_policy", "analysis"), ev.check_analysis)
    require((cal_digest, pol_digest) == (frozen["records"]["dev_cal"], frozen["records"]["dev_policy"]), "Phase 1 record digests differ from the freeze.")
    require((len(cal_tasks), len(pol_tasks)) == tuple(frozen["coverage"].values()), "Phase 1 coverage differs from the freeze.")
    policy = ev.measure(pol_tasks, results)
    same("dev_policy measurement", policy, p1["policy"]["measurement"])
    calibration = ev.calibrate(cal_tasks, raws, frozen["calibration"]["completed_by_deadline"])
    # The fit runs scipy's optimizer: Kaggle (Linux) and this laptop agree on every integer and verdict, and on the
    # floats to the last digits only. A difference above 1e-9 relative would stop the part.
    float_gap = closeness(calibration, p1["calibration"])
    require(float_gap < 1e-9, "Calibration does not recompute.")
    same("calibration extraction", calibration["extraction"], p1["calibration"]["extraction"])
    require(calibration["assessment"]["status"] == p1["calibration"]["assessment"]["status"]
            and calibration["assessment"]["failed_checks"] == p1["calibration"]["assessment"]["failed_checks"], "Calibration verdict differs.")
    out["phase1"] = {"dev_cal_questions": len(cal_tasks), "dev_policy_questions": len(pol_tasks),
                     "calibration_status": calibration["assessment"]["status"], "calibration_failed_checks": calibration["assessment"]["failed_checks"],
                     "calibration_max_relative_float_difference": float_gap, "extraction": calibration["extraction"],
                     "policy_micro": policy["candidate_metrics"]["micro"], "policy_decision": p1["policy"]["decision"],
                     "policy_confidence": p1["policy"]["confidence"], "record_digests": {"dev_cal": cal_digest, "dev_policy": pol_digest}}

    # 4. Task 1: the official test, from the saved records against the frozen gold.
    tasks, coverage = ev.test_tasks(prompts)
    same("test coverage", coverage, p2["coverage"])
    identity = ev.run_identity("test", "analysis")
    require(identity == p2["identity_sha256"], "The run identity does not recompute from this code and configuration.")
    with zipfile.ZipFile(run / "phase2_records.zip") as archive:
        test_results, test_digest = load_records(archive, "test", tasks, identity, ev.check_analysis)
    require(test_digest == p2["records"] and len(tasks) == 4182, "The test records differ from the report.")
    scores = ev.score_test(tasks, test_results)
    same("phase 2 results", scores, p2["results"])
    out["test_records_digest"] = test_digest

    # 5. Task 2: the ship rule, exact.
    v1_full = scores["full_official_test"]["frozen_candidate_pipeline_anchored"]
    v0_full = v0["results"]["full_official_test"]["frozen_candidate_pipeline_anchored"]
    v1_sens = scores["known_overlap_sensitivity"]["frozen_candidate_pipeline_anchored"]
    v0_sens = v0["results"]["known_overlap_sensitivity"]["frozen_candidate_pipeline_anchored"]
    m1, m0 = v1_full["candidate_metrics"]["micro"], v0_full["candidate_metrics"]["micro"]
    require((m0["tp"], m0["fp"], m0["fn"]) == (1797, 6377, 846) and Fraction(2 * 1797, 2 * 1797 + 6377 + 846) == SHIP_F1,
            "v0's counts do not give the declared 3594/10817.")
    exact_f1 = Fraction(2 * m1["tp"], 2 * m1["tp"] + m1["fp"] + m1["fn"])
    out["ship_rule"] = {"v1_micro_f1_exact": f"{exact_f1.numerator}/{exact_f1.denominator}", "threshold_exact": "3594/10817",
                        "v1_micro_f1": float(exact_f1), "threshold": float(SHIP_F1), "f1_above_threshold": exact_f1 > SHIP_F1,
                        "v1_false_highlights": m1["fp"], "false_highlight_limit": SHIP_FP, "within_limit": m1["fp"] <= SHIP_FP,
                        "ships": bool(exact_f1 > SHIP_F1 and m1["fp"] <= SHIP_FP)}

    # 6. Task 3: the paired bootstrap, with v0's draw checked against v0's own reported interval first.
    fam1, fam0 = family_table(v1_full["per_family"]), family_table(v0_full["per_family"])
    reproduce_v0_precision_interval(v0_full, fam0)
    reproduce_v0_precision_interval(v1_full, fam1)
    out["bootstrap"] = bootstrap_difference(fam1, fam0)

    # 7. Tables for the write-up.
    cut = p2["v0_cut_categories"]
    out["tables"] = {"full": {"v0": v0_full["candidate_metrics"]["micro"], "v1": m1,
                              "v0_macro_f1": v0_full["candidate_metrics"]["macro_f1"], "v1_macro_f1": v1_full["candidate_metrics"]["macro_f1"]},
                     "sensitivity": {"v0": v0_sens["candidate_metrics"]["micro"], "v1": v1_sens["candidate_metrics"]["micro"],
                                     "v0_macro_f1": v0_sens["candidate_metrics"]["macro_f1"],
                                     "v1_macro_f1": v1_sens["candidate_metrics"]["macro_f1"]},
                     "documents": {"v0": v0_full["document_distributions"], "v1": v1_full["document_distributions"]},
                     "sensitivity_documents": {"v0": v0_sens["document_distributions"], "v1": v1_sens["document_distributions"]},
                     "strata": {"v0": v0_full["strata"], "v1": v1_full["strata"]},
                     "zero_candidate": {"v0": v0_full["zero_candidate_questions"], "v1": v1_full["zero_candidate_questions"],
                                        "v0_with_gold": v0_full["positive_questions_without_candidates"],
                                        "v1_with_gold": v1_full["positive_questions_without_candidates"]},
                     "uncertainty": {"v0": v0_full["candidate_uncertainty"], "v1": v1_full["candidate_uncertainty"]},
                     "categories_cut": category_changes(v0_full, v1_full, cut)}
    out["processing_incomplete"] = {"full": incomplete_cause(v0_full, v1_full, cut), "sensitivity": incomplete_cause(v0_sens, v1_sens, cut)}
    path = Path(args.out) if args.out else run / "final_analysis.json"
    path.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({k: out[k] for k in ("files", "dev_select", "ship_rule", "bootstrap")}, indent=2))
    print("phase1:", json.dumps(out["phase1"]["policy_micro"]), out["phase1"]["calibration_status"], out["phase1"]["calibration_failed_checks"],
          "calibration max relative float gap:", out["phase1"]["calibration_max_relative_float_difference"])
    print("wrote", path)


if __name__ == "__main__":
    main()
