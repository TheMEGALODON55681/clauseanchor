"""Export one arm's selected checkpoint as a clauseanchor-candidate-only-v1 bundle.

Run: python ml/v1/v1_export.py --arm A
Weights leave training only as model.safetensors. Nothing is overwritten.
"""

import argparse
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from v1_common import BASE, CONFIG, REPO, canonical_sha256, code_sha256, read_json, require

import torch
from safetensors.torch import save_file

import cuad_checkpoints as checkpoints
from prepare_cuad_baseline import verify_file, verify_ignored_assets
from clauseanchor_core.artifacts import PACKAGES, file_spec, runtime_versions, write_json
from clauseanchor_core.artifacts_v1 import FILES, FORMAT, code_hashes, decoder_settings, verify_bundle
from clauseanchor_core._inference_v1 import qa_model
import v1_assets


def load_trained(repo, arm, run_name, latest=False):
    """The selected checkpoint of a finished run, or the latest one for a smoke check."""
    root = repo / BASE / run_name
    identity = read_json(root / "identity.json")
    require(identity["arm"] == arm, "Training run is for another arm.")
    run_sha = canonical_sha256(identity)
    directory, manifest, progress = checkpoints.latest(root, run_sha)
    if not latest:
        require(identity["declared_run"] and progress["completed"] and progress["best_checkpoint"],
                "Not a finished declared run; nothing is selected.")
        directory = root / "checkpoints" / progress["best_checkpoint"]
        manifest = read_json(directory / "manifest.json")
        require(manifest["run_sha256"] == run_sha and manifest["checkpoint"] == directory.name,
                "Selected checkpoint belongs to another run.")
        for name, spec in manifest["files"].items():
            verify_file(directory / name, spec)
    payload = torch.load(directory / "training.pt", map_location="cpu", weights_only=True)
    require(payload["run_sha256"] == run_sha, "Checkpoint state belongs to another run.")
    model = qa_model(v1_assets.directory(repo, arm) / "config.json", arm)
    model.load_state_dict(payload["model"], strict=True)
    require(all(torch.isfinite(p).all().item() for p in model.parameters()), "Nonfinite trained weights.")
    binding = {"training_identity": identity, "selected_checkpoint": manifest["checkpoint"],
               "checkpoint_files": manifest["files"], "global_step": progress["global_step"],
               "training_completed": progress["completed"], "dev_select_macro_f1": progress["best_score"]}
    return model.eval(), binding


def export(repo, arm, run_name, target_name, latest=False):
    runtime = runtime_versions()
    target = repo / "models" / target_name
    verify_ignored_assets(repo, [f"models/{target_name}/{n}" for n in FILES | {"manifest.json"}])
    require(not target.exists(), "Bundle already exists; it is never replaced.")
    v1_assets.verify(repo, arm)
    model, binding = load_trained(repo, arm, run_name, latest)
    declared = CONFIG["arms"][arm]
    provenance = {**binding, "arm": arm, "experiment_sha256": canonical_sha256(CONFIG),
                  "backbone": {"repo_id": declared["repo_id"], "revision": declared["revision"],
                               "files": v1_assets.file_specs(repo, arm)},
                  "code_sha256": code_sha256("ml/v1/v1_export.py", "ml/v1/v1_assets.py"),
                  "export_runtime": runtime, "smoke_only": latest}
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".candidate-export-", dir=target.parent) as temporary:
        staging = Path(temporary) / "bundle"
        staging.mkdir()
        save_file({n: p.detach().cpu().contiguous() for n, p in model.state_dict().items()},
                  str(staging / "model.safetensors"))
        model.config.architectures = [type(model).__name__]
        model.config.to_json_file(str(staging / "config.json"), use_diff=False)
        v1_assets.tokenizer_backend(repo, arm).save(str(staging / "tokenizer.json"))
        for name in ("catalogue.json", "category_questions.json"):
            shutil.copyfile(repo / "ml/configs" / name, staging / name)
        shutil.copyfile(repo / "ml/requirements-inference.txt", staging / "requirements-inference.txt")
        write_json(staging / "decoder.json", decoder_settings(arm))
        write_json(staging / "provenance.json", provenance)
        manifest = {"format": FORMAT, "contract_version": "2.0", "arm": arm,
                    "checkpoint": binding["selected_checkpoint"],
                    "files": {n: file_spec(staging / n) for n in sorted(FILES)},
                    "code_sha256_lf": code_hashes(), "required_packages": PACKAGES,
                    "validation_scope": "unvalidated", "release_status": "experimental_candidate_only"}
        write_json(staging / "manifest.json", manifest)
        digest = canonical_sha256(manifest)
        verify_bundle(staging, digest)
        os.rename(staging, target)
    print(f"PASS: exported arm {arm} {binding['selected_checkpoint']} to models/{target_name}/", flush=True)
    print(f"Manifest SHA-256 (canonical JSON): {digest}", flush=True)
    return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=("A", "B"), required=True)
    parser.add_argument("--run-name")
    args = parser.parse_args()
    arm = args.arm.lower()
    export(REPO, args.arm, args.run_name or f"training_v1_arm_{arm}", f"clauseanchor_candidate_v1_{arm}")


if __name__ == "__main__":
    main()
