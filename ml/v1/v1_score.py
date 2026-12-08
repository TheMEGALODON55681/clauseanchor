"""The declared selection measure on dev_select: the candidates the app would show.

Run: python ml/v1/v1_score.py --arm A
Exact duplicates removed, margin above 0, no overlaps, no cap, matched by v0's
unchanged match_counts. Every question's candidates are saved so that the
figures can be recomputed without the model.
"""

import argparse

from v1_common import BASE, CONFIG, REPO, canonical_sha256, read_json, require

import numpy as np
import torch

from cuad_development import match_counts
from run_cuad_baseline import atomic_json
from clauseanchor_core._inference import disjoint_candidates, window_candidates
import v1_export
import v1_features


def score(model, feature_root, manifest, device, batch_size=4):
    model.eval()
    rows, entries = [], manifest["partitions"]["dev_select"]
    with torch.inference_mode():
        for number, entry in enumerate(entries):
            directory = feature_root / entry["path"]
            group = read_json(directory / "source.json")["source_group"]
            require(group["official_split"] == "train", "Official test cannot enter development selection.")
            arrays = {n: np.load(directory / (n + ".npy"), allow_pickle=False)
                      for n in ("input_ids", "attention_mask", "sequence_ids", "offsets", "question_ranges")}
            questions = [(p, q) for p in group["paragraphs"] for q in p["questions"]]
            for (paragraph, question), (begin, end) in zip(questions, arrays["question_ranges"].tolist()):
                candidates = []
                for offset in range(begin, end, batch_size):
                    stop = min(offset + batch_size, end)
                    ids = torch.tensor(arrays["input_ids"][offset:stop], dtype=torch.long, device=device)
                    mask = torch.tensor(arrays["attention_mask"][offset:stop], dtype=torch.long, device=device)
                    with torch.autocast(device_type=device.type, dtype=torch.float16, enabled=device.type == "cuda"):
                        output = model(input_ids=ids, attention_mask=mask)
                    starts, ends = output.start_logits.float().cpu().numpy(), output.end_logits.float().cpu().numpy()
                    for j, row in enumerate(range(offset, stop)):
                        candidates.extend(window_candidates(starts[j], ends[j], arrays["sequence_ids"][row],
                                                            arrays["offsets"][row], paragraph["context"], row,
                                                            row > begin, row < end - 1))
                shown = disjoint_candidates(candidates)
                rows.append({"question_id": question["question_id"], "category_id": question["category_id"],
                             "group_id": group["group_id"], "windows": end - begin,
                             "candidates": [[c["start"], c["end"], c["margin"]] for c in shown],
                             "counts": match_counts(shown, question["answers"])})
            print(f"  scored document {number + 1}/{len(entries)}", flush=True)
    tp, fp, fn = (sum(r["counts"][k] for r in rows) for k in ("tp", "fp", "fn"))
    return {"documents": len(entries), "questions": len(rows), "tp": tp, "fp": fp, "fn": fn,
            "micro_f1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None, "rows": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=("A", "B"), required=True)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--feature-run")
    parser.add_argument("--run-name")
    args = parser.parse_args()
    arm = args.arm.lower()
    feature_root = REPO / BASE / (args.feature_run or f"features_v1_arm_{arm}")
    run_name = args.run_name or f"training_v1_arm_{arm}"
    identity, manifest = v1_features.load(feature_root, args.arm)
    model, binding = v1_export.load_trained(REPO, args.arm, run_name)
    trained = binding["training_identity"]
    require(trained["feature_identity_sha256"] == canonical_sha256(identity)
            and trained["feature_manifest_sha256"] == canonical_sha256(manifest),
            "These features are not the ones the run trained with.")
    device = torch.device(args.device)
    result = score(model.to(device), feature_root, manifest, device, args.batch_size)
    selection = CONFIG["selection"]
    require(result["documents"] == CONFIG["baseline_v0"]["dev_select"]["documents"], "Not the whole of dev_select.")
    report = {**binding, "arm": args.arm, "experiment_sha256": canonical_sha256(CONFIG),
              "false_highlights_at_most": selection["false_highlights_at_most"],
              "within_false_highlight_limit": result["fp"] <= selection["false_highlights_at_most"], **result}
    atomic_json(REPO / BASE / run_name / "selection_score.json", report)
    print(f"Arm {args.arm}: tp {result['tp']}, fp {result['fp']}, fn {result['fn']}, micro F1 {result['micro_f1']:.6f}")


if __name__ == "__main__":
    main()
