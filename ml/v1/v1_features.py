"""v1 features: v0's targets and array layout, with up to 128 question tokens.

Run: python ml/v1/v1_features.py --arm A            builds all four partitions
     python ml/v1/v1_features.py --arm B --survey   counts windows, writes no arrays
A full partition must give the declared window count. Shards are never
overwritten; a changed input, code file or runtime refuses the directory.
"""

import argparse
from collections import Counter
import gc
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
from tempfile import TemporaryDirectory

from v1_common import BASE, CONFIG, REPO, canonical_sha256, code_sha256, frozen_bundle, read_json, require

from freeze_cuad_splits import ROLES
from prepare_cuad_baseline import verify_file, verify_ignored_assets
from prepare_cuad_features import (ARRAYS, COUNTS, IGNORE, NEGATIVE, POSITIVE, align_answers, file_spec,
                                   window_targets, write_json)
from run_cuad_baseline import atomic_json, run_lock
from clauseanchor_core._inference_v1 import FeatureTokenizer
import v1_assets

CODE = ("ml/v1/v1_features.py", "ml/v1/v1_assets.py", "ml/clauseanchor_core/_inference_v1.py",
        "ml/clauseanchor_core/artifacts_v1.py", "ml/scripts/prepare_cuad_features.py")


def build_shard(directory, group, tokenizer):
    import numpy as np
    contexts, questions, total = {}, [], 0
    for paragraph in group["paragraphs"]:
        raw, offsets = contexts[paragraph["index"]] = tokenizer.context(paragraph["context"])
        for question in paragraph["questions"]:
            n = tokenizer.window_count(raw, question["question"])
            questions.append((paragraph, question, total, total + n))
            total += n
    require(total > 0, "Empty source group.")
    arrays = {name: np.zeros((len(questions) if name == "question_ranges" else total, *ARRAYS[name][1]),
                             dtype=ARRAYS[name][0])
              for name in ("input_ids", "attention_mask", "sequence_ids", "offsets", "window_index", "question_ranges")}
    pairs, refs, audits = [], [], []
    counts = Counter({k: 0 for k in COUNTS})
    counts.update(groups=1, questions=len(questions), windows=total)
    for qi, (paragraph, question, begin, end) in enumerate(questions):
        context, answers = paragraph["context"], question["answers"]
        raw, offsets = contexts[paragraph["index"]]
        require(question["is_impossible"] is (not bool(answers)), "Question answerability differs from gold.")
        aligned = align_answers(context, offsets, answers)
        arrays["question_ranges"][qi] = (begin, end)
        statuses, row = Counter(), begin
        for token_start, window, positions in tokenizer.windows(raw, offsets, question["question"]):
            status, targets = window_targets(answers, aligned, token_start, positions, window.offsets)
            arrays["input_ids"][row] = window.ids
            arrays["attention_mask"][row] = window.attention_mask
            arrays["sequence_ids"][row] = [-1 if s is None else s for s in window.sequence_ids]
            arrays["offsets"][row] = [span if s == 1 else (-1, -1)
                                      for span, s in zip(window.offsets, window.sequence_ids)]
            arrays["window_index"][row] = (qi, token_start, status)
            for (start, stop), occurrences in sorted(targets.items()):
                refs.extend((len(pairs), original) for original in occurrences)
                pairs.append((row, start, stop))
            statuses[status] += 1
            row += 1
        require(row == end, "Incomplete question windows.")
        counts["positive_questions" if answers else "no_answer_questions"] += 1
        counts["positive_questions_without_usable_windows"] += int(bool(answers) and not statuses[POSITIVE])
        for status, name in ((NEGATIVE, "negative_windows"), (POSITIVE, "positive_windows"), (IGNORE, "ignored_windows")):
            counts[name] += statuses[status]
        for answer in aligned:
            counts["answer_occurrences"] += 1
            counts["covered_answer_occurrences"] += int(answer["usable_windows"] > 0)
            counts["long_answer_occurrences"] += int(answer["reason"] == "longer_than_256_tokens")
            counts["unmapped_answer_occurrences"] += int(answer["reason"] == "unmapped_boundary")
            counts["regular_window_gap_occurrences"] += int(answer["reason"] is None and not answer["usable_windows"])
            counts["projected_boundary_occurrences"] += int(answer["start_token"] is not None
                                                            and not answer["exact_boundaries"])
        used = len(tokenizer.question(question["question"]).ids)
        audits.append({"question_index": qi, "paragraph_index": paragraph["index"],
                       "question_id": question["question_id"], "category_id": question["category_id"],
                       "question_tokens": used, "window_range": [begin, end], "answers": aligned})
    counts["unique_gold_pairs"] = sum(start != 0 for _, start, _ in pairs)
    for name, values in (("gold_pairs", pairs), ("gold_refs", refs)):
        dtype, tail = ARRAYS[name]
        arrays[name] = np.asarray(values, dtype=dtype).reshape((-1, *tail))
    files = {}
    for name, value in arrays.items():
        np.save(directory / (name + ".npy"), value, allow_pickle=False)
        files[name + ".npy"] = file_spec(directory / (name + ".npy"))
    write_json(directory / "source.json", {"source_group": group, "question_audit": audits})
    files["source.json"] = file_spec(directory / "source.json")
    manifest = {"group_id": group["group_id"], "source_group_sha256": canonical_sha256(group),
                "summary": dict(counts), "files": files}
    write_json(directory / "manifest.json", manifest)
    return manifest


def verify_shard(directory, group_sha256):
    """As v0 checks a shard: its hashes, the source it holds and each array's type."""
    import numpy as np
    manifest = read_json(directory / "manifest.json")
    require(manifest["source_group_sha256"] == group_sha256
            and set(manifest["files"]) == {name + ".npy" for name in ARRAYS} | {"source.json"},
            "Feature shard source or file set differs.")
    for name, spec in manifest["files"].items():
        verify_file(directory / name, spec)
    require(canonical_sha256(read_json(directory / "source.json")["source_group"]) == group_sha256,
            "Saved source group differs from the frozen source.")
    for name, (dtype, tail) in ARRAYS.items():
        value = np.load(directory / (name + ".npy"), mmap_mode="r", allow_pickle=False)
        require(value.dtype == np.dtype(dtype) and value.shape[1:] == tail, "Feature array shape or dtype differs.")
        del value
    return manifest


def load(root, arm):
    """A completed feature directory, with every shard file verified."""
    identity, manifest = read_json(root / "identity.json"), read_json(root / "manifest.json")
    require(identity["arm"] == manifest["arm"] == arm and manifest["complete"] is True
            and manifest["feature_identity_sha256"] == canonical_sha256(identity), "Feature run is incomplete or for another arm.")
    require(identity["code_sha256"] == code_sha256(*CODE), "Feature code changed since these features were built.")
    for split, entries in manifest["partitions"].items():
        require(len(entries) == len(identity["groups"][split]), "Missing feature group.")
        for entry, group_sha in zip(entries, identity["groups"][split]):
            require(entry["path"] == f"{split}/{group_sha[:24]}", "Feature shard order differs.")
            require(canonical_sha256(verify_shard(root / entry["path"], group_sha)) == entry["manifest_sha256"],
                    "Shard manifest digest differs.")
    return identity, manifest


def build(repo, arm, run_name, groups, frozen):
    """groups: {partition: [source groups]}. Full partitions are checked against the declared counts."""
    v1_assets.verify(repo, arm)
    versions = {n: importlib.metadata.version(n) for n in ("numpy", "tokenizers", "transformers")}
    identity = {"feature_version": "v1", "arm": arm, "features": CONFIG["features"],
                "backbone_files": v1_assets.file_specs(repo, arm),
                "frozen_manifest_sha256": canonical_sha256(frozen["manifest.json"]),
                "runtime": {"python": platform.python_version(), "packages": versions},
                "code_sha256": code_sha256(*CODE),
                "groups": {split: [canonical_sha256(g) for g in rows] for split, rows in groups.items()}}
    root = repo / BASE / run_name
    verify_ignored_assets(repo, [f"{BASE}/{run_name}/{n}" for n in ("identity.json", "manifest.json", "run.lock")])
    tokenizer = FeatureTokenizer(v1_assets.tokenizer_backend(repo, arm), arm)
    with run_lock(root):
        atomic_json(root / "identity.json", identity)
        entries = {}
        for split, rows in groups.items():
            entries[split] = []
            for index, group in enumerate(rows):
                group_sha = canonical_sha256(group)
                directory = root / split / group_sha[:24]
                if not directory.exists():
                    directory.parent.mkdir(parents=True, exist_ok=True)
                    print(f"{split} group {index + 1}/{len(rows)}", flush=True)
                    with TemporaryDirectory(prefix=".pending-", dir=directory.parent) as temporary:
                        stage = Path(temporary) / "shard"
                        stage.mkdir()
                        build_shard(stage, group, tokenizer)
                        stage.rename(directory)
                    gc.collect()
                manifest = verify_shard(directory, group_sha)
                entries[split].append({"path": f"{split}/{group_sha[:24]}",
                                       "manifest_sha256": canonical_sha256(manifest), "summary": manifest["summary"]})
            windows = sum(e["summary"]["windows"] for e in entries[split])
            if identity["groups"][split] == [canonical_sha256(g) for g in frozen[split + ".json"]["groups"]]:
                declared = CONFIG["windows_by_partition"]["partitions"][split][arm]
                require(windows == declared, f"{split}: {windows} windows, the declaration records {declared}.")
            print(f"{split}: {windows} windows", flush=True)
        atomic_json(root / "manifest.json", {"feature_identity_sha256": canonical_sha256(identity), "arm": arm,
                                             "partitions": entries, "complete": True})
    return root


def survey(tokenizer, groups):
    """Tokenize without writing arrays: windows, unknown tokens, and a digest of ids and offsets."""
    unknown_id = tokenizer.raw.token_to_id("<unk>" if tokenizer.spec["model_type"] == "roberta" else "[UNK]")
    digest, windows, tokens, unknown, characters = hashlib.sha256(), 0, 0, 0, set()
    for group in groups:
        for paragraph in group["paragraphs"]:
            raw, offsets = tokenizer.context(paragraph["context"])
            tokens += len(raw.ids)
            for token, (start, end) in zip(raw.ids, offsets):
                if token == unknown_id:
                    unknown += 1
                    characters.update(paragraph["context"][start:end])
            digest.update(json.dumps([raw.ids, offsets]).encode())
            for question in paragraph["questions"]:
                windows += tokenizer.window_count(raw, question["question"])
                digest.update(json.dumps(tokenizer.question(question["question"]).ids).encode())
    return {"documents": len(groups), "windows": windows, "context_tokens": tokens, "unknown_tokens": unknown,
            "distinct_unknown_code_points": len(characters), "ids_and_offsets_sha256": digest.hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=("A", "B"), required=True)
    parser.add_argument("--partition", choices=tuple(ROLES), action="append")
    parser.add_argument("--run-name")
    parser.add_argument("--survey", action="store_true")
    parser.add_argument("--tokenizer-json", help="survey a bundle's tokenizer.json instead of the pinned files")
    args = parser.parse_args()
    frozen = frozen_bundle(REPO)
    splits = args.partition or list(ROLES)
    if not args.survey:
        name = args.run_name or f"features_v1_arm_{args.arm.lower()}"
        build(REPO, args.arm, name, {s: frozen[s + ".json"]["groups"] for s in splits}, frozen)
        return
    if args.tokenizer_json:
        from tokenizers import Tokenizer
        backend = Tokenizer.from_file(args.tokenizer_json)
    else:
        v1_assets.verify(REPO, args.arm)
        backend = v1_assets.tokenizer_backend(REPO, args.arm)
    tokenizer = FeatureTokenizer(backend, args.arm)
    for split in splits:
        result = survey(tokenizer, frozen[split + ".json"]["groups"])
        declared = CONFIG["windows_by_partition"]["partitions"][split][args.arm]
        print(f"{split}: {json.dumps(result)} declared_windows={declared}", flush=True)
        require(result["windows"] == declared, f"{split}: window count differs from the declaration.")


if __name__ == "__main__":
    main()
