"""Pinned backbones and tokenizers for both arms.

Run: python ml/v1/v1_assets.py --arm A   (or B). Downloads only missing files.
Arm A uses v0's script unchanged. Arm B publishes a pickle checkpoint, so every
file is checked by size and SHA-256 before anything opens it, and the weights
load with weights_only=True under the declared key rule.
"""

import argparse
from collections.abc import Mapping
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from v1_common import CONFIG, REPO, read_json, require

from prepare_cuad_baseline import acquire, verify_file, verify_ignored_assets
import prepare_cuad_training_assets as roberta
from clauseanchor_core._inference_v1 import qa_model

HEADS = ("lm_predictions.", "mask_predictions.")
POSITION_IDS = "deberta.embeddings.position_ids"
# The published file keeps this table although its config feeds no positions into the input.
POSITION_TABLE = "deberta.embeddings.position_embeddings.weight"


def directory(repo, arm):
    return repo / CONFIG["arms"][arm]["asset_directory"]


def file_specs(repo, arm):
    return read_json(repo / roberta.CONFIG)["files"] if arm == "A" else CONFIG["arms"]["B"]["files"]


def verify(repo, arm):
    root = directory(repo, arm)
    if arm == "A":
        config = read_json(repo / roberta.CONFIG)
        roberta.validate_config(config)
        roberta.verify_local_assets(root, config)
    else:
        for name, spec in file_specs(repo, arm).items():
            verify_file(root / name, spec)
        require(not any((root / n).exists() for n in ("tokenizer.json", "added_tokens.json", "special_tokens_map.json")),
                "Unpinned tokenizer override file found.")
    return root


def prepare(repo, arm):
    if arm == "A":
        roberta.prepare(repo)
        return verify(repo, arm)
    root, spec_by_name = directory(repo, arm), file_specs(repo, arm)
    declared = CONFIG["arms"][arm]
    verify_ignored_assets(repo, [f"{declared['asset_directory']}/{n}" for n in spec_by_name])
    root.mkdir(parents=True, exist_ok=True)
    for name, spec in spec_by_name.items():
        if (root / name).exists():
            continue
        print(f"Downloading pinned backbone file: {name} ({spec['size_bytes']} bytes)", flush=True)
        url = f"https://huggingface.co/{declared['repo_id']}/resolve/{declared['revision']}/{name}?download=true"
        with TemporaryDirectory(prefix=".prepare-", dir=root) as temporary:
            acquire(url, Path(temporary) / name, spec)
            os.replace(Path(temporary) / name, root / name)
    return verify(repo, arm)


def tokenizer_backend(repo, arm):
    """The tokenizers.Tokenizer built from the pinned files (arm B needs sentencepiece)."""
    root = directory(repo, arm)
    if arm == "A":
        from transformers import RobertaTokenizerFast
        return RobertaTokenizerFast.from_pretrained(str(root), local_files_only=True,
                                                    add_prefix_space=False, trim_offsets=True).backend_tokenizer
    from transformers import DebertaV2TokenizerFast
    return DebertaV2TokenizerFast.from_pretrained(str(root), local_files_only=True).backend_tokenizer


def load_deberta_encoder(model, path):
    """The declared rule: every encoder tensor, known heads dropped, anything else refused."""
    import torch
    stored = torch.load(path, map_location="cpu", weights_only=True)
    require(isinstance(stored, Mapping) and all(isinstance(k, str) and torch.is_tensor(v) for k, v in stored.items()),
            "Checkpoint is not a mapping of names to tensors.")
    stored = {k: v.float() if v.is_floating_point() else v for k, v in stored.items()}
    if not model.config.position_biased_input:
        stored.pop(POSITION_TABLE, None)
    position_ids = stored.pop(POSITION_IDS, None)
    if position_ids is not None:
        own = getattr(model.deberta.embeddings, "position_ids", None)
        require(own is not None and position_ids.dtype == own.dtype and torch.equal(position_ids, own),
                "Stored position IDs differ from the model's own buffer.")
    encoder = {k: v for k, v in stored.items() if k.startswith("deberta.")}
    expected = {k for k in model.state_dict() if k.startswith("deberta.")}
    other = sorted(k for k in stored if not k.startswith(("deberta.", *HEADS)))
    require(set(encoder) == expected and not other,
            f"Backbone keys differ from the declared rule; missing {sorted(expected - set(encoder))[:5]}, "
            f"unexpected {(sorted(set(encoder) - expected) + other)[:5]}.")
    loaded = model.load_state_dict(encoder, strict=False)
    require(set(loaded.missing_keys) == {"qa_outputs.weight", "qa_outputs.bias"} and not loaded.unexpected_keys,
            "Unexpected QA initialization result.")


def initialize(repo, arm, seed=42):
    """Caller verifies the files first. The new QA head is drawn under the seed."""
    import torch
    if arm == "A":
        from cuad_training import initialize_qa_model
        return initialize_qa_model(directory(repo, arm), seed)
    torch.manual_seed(seed)
    model = qa_model(directory(repo, arm) / "config.json", arm)
    load_deberta_encoder(model, directory(repo, arm) / "pytorch_model.bin")
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    return model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=("A", "B"), required=True)
    args = parser.parse_args()
    root = prepare(REPO, args.arm)
    print(f"PASS: arm {args.arm} backbone files verified in {root.relative_to(REPO).as_posix()}/")


if __name__ == "__main__":
    main()
