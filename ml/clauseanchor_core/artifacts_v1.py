"""Offline, fail-closed verification of a clauseanchor-candidate-only-v1 bundle.

Standard library only. The seven v0 core files stay as they are: v0's manifest
records their digests, so v1 lives beside them.
"""

from pathlib import Path
import hashlib

from .artifacts import (
    CODE_FILES as V0_CODE_FILES, DECODER as V0_DECODER, PACKAGES,
    canonical_sha256, read_json, require, verify_file,
)


FORMAT = "clauseanchor-candidate-only-v1"
MAX_QUESTION_TOKENS = 128
ARMS = {
    "A": {"model_type": "roberta", "special_tokens": 4, "cls_id": 0, "pad_id": 1,
          "pad_token": "<pad>", "repair_offsets": False, "attention": "sdpa"},
    "B": {"model_type": "deberta-v2", "special_tokens": 3, "cls_id": 1, "pad_id": 0,
          "pad_token": "[PAD]", "repair_offsets": True, "attention": "eager"},
}
FILES = {"model.safetensors", "config.json", "tokenizer.json", "catalogue.json",
         "category_questions.json", "decoder.json", "requirements-inference.txt", "provenance.json"}
CODE_FILES = (*V0_CODE_FILES, "artifacts_v1.py", "_inference_v1.py", "analyzer_v1.py")


def decoder_settings(arm):
    return {**{k: v for k, v in V0_DECODER.items() if k != "checkpoint"},
            "version": "candidate-only-v1-disjoint-reference", "arm": arm,
            "max_question_tokens": MAX_QUESTION_TOKENS, "question_over_limit": "refused_never_cut",
            "special_tokens_in_pair": ARMS[arm]["special_tokens"], "attention": ARMS[arm]["attention"],
            "context_offsets": ("leading_whitespace_trimmed_dropped_characters_absorbed"
                                if ARMS[arm]["repair_offsets"] else "tokenizer_offsets")}


def code_hashes():
    root = Path(__file__).parent
    return {name: hashlib.sha256((root / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for name in CODE_FILES}


def verify_bundle(directory, expected_sha256):
    """The independently supplied canonical manifest digest is the trust anchor."""
    root = Path(directory)
    require(isinstance(expected_sha256, str) and len(expected_sha256) == 64
            and all(c in "0123456789abcdef" for c in expected_sha256), "Supply the export's manifest SHA-256.")
    manifest = read_json(root / "manifest.json")
    require(canonical_sha256(manifest) == expected_sha256, "Manifest digest mismatch.")
    require(manifest.get("format") == FORMAT and manifest.get("contract_version") == "2.0"
            and manifest.get("arm") in ARMS and isinstance(manifest.get("checkpoint"), str),
            "Wrong inference artifact format/arm/checkpoint/contract.")
    require(set(manifest["files"]) == FILES, "Unexpected artifact inventory.")
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    require(actual == FILES | {"manifest.json"}
            and not any(p.is_symlink() for p in root.rglob("*")), "Extra/missing/linked bundle files.")
    for name, spec in manifest["files"].items():
        verify_file(root / name, spec)
    require(manifest["code_sha256_lf"] == code_hashes(), "Installed inference code differs; export a new artifact version.")
    require(read_json(root / "decoder.json") == decoder_settings(manifest["arm"]), "Decoder settings differ.")
    require(manifest["required_packages"] == PACKAGES, "Runtime requirements differ.")
    provenance = read_json(root / "provenance.json")
    require(provenance["arm"] == manifest["arm"] and provenance["selected_checkpoint"] == manifest["checkpoint"],
            "Wrong arm/checkpoint provenance.")
    catalogue, prompts = read_json(root / "catalogue.json"), read_json(root / "category_questions.json")
    require(prompts["catalogue_content_sha256"] == canonical_sha256(catalogue), "Question/catalogue binding differs.")
    rows, questions = catalogue["categories"], prompts["questions"]
    require(len(rows) == len(questions) == 46 and len({r["id"] for r in rows}) == 46
            and {r["category_id"] for r in questions} == {r["id"] for r in rows}, "Invalid category inventory.")
    require(all(r["support_status"] == "not_validated" for r in rows), "v1 must not claim validated categories.")
    supported = {r["id"] for r in rows if r["source"] == "cuad"}
    require(len(supported) == 41 and all(bool(q["cuad_annotated"]) == (q["category_id"] in supported)
            and isinstance(q["question"], str) and q["question"] for q in questions), "Invalid prompt support.")
    return manifest, catalogue, {q["category_id"]: q["question"] for q in questions if q["category_id"] in supported}
