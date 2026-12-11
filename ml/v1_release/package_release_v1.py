"""Package the trained v1 bundle as the `model-v1` release asset, without any model run.

Shape of the v0 release: `models/<bundle folder>/`, an `evidence/` folder, the evaluation doc, the
runtime source, and a `release-manifest.json` that lists every file with its size and SHA-256. The
v0 scripts in ml/scripts are frozen and pinned to v0, so this is a separate script. Nothing is
uploaded. Standard library only, plus the core's own helpers.

    python ml/v1_release/package_release_v1.py

Reads data/processed/cuad/kaggle_v1_a/ (gitignored) and writes
data/processed/cuad/release_v1/clauseanchor-candidate-v1.zip and receipt.json beside it.
"""

import hashlib
import json
import os
import shutil
import stat
import sys
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clauseanchor_core.artifacts import canonical_sha256, file_spec, read_json, require, write_json  # noqa: E402
from clauseanchor_core.artifacts_v1 import CODE_FILES, FILES as BUNDLE_FILES, FORMAT, verify_bundle  # noqa: E402

VERSION = "clauseanchor-candidate-v1"
RUN = "data/processed/cuad/kaggle_v1_a"
ROOT = "data/processed/cuad/release_v1"
BUNDLE = "clauseanchor_candidate_v1_a"
ARTIFACT = f"models/{BUNDLE}"
MANIFEST = "release-manifest.json"
ZIP_NAME = VERSION + ".zip"
RECEIPT = "receipt.json"
MAX_ASSET_BYTES = 2 * 1024**3  # the limit of a GitHub release asset
BUNDLE_ZIP_PIN = "5c5f4f6e77ac1125536eaa8cde1688c650b03112b4d77ae6551d4e2fbbdf46c0"
ARTIFACT_PIN = "76e6611fcb9b6c3b35fed67c59c0354dfcaaee5d9137eb81c871ec3fbf82c032"
WEIGHTS_PIN = "97220e5641556a862af7fd6d444af06c370ae6cb70a39a060243c18491edca9f"
# name -> (how the digest is taken, digest). "file" is the SHA-256 of the bytes and "json" the
# canonical-JSON digest. The first four are in docs/ml/V1_FinalEvaluation.md, "Artifact
# identities". run_summary.json has no digest there, so its pin comes from this packaging run.
EVIDENCE = {
    "phase2_report.json": ("json", "6093a1b4fe2b98d5680b2f3ba6018c1a1a8c1b0339955241f01c8614cda5515f"),
    "phase1_frozen.json": ("file", "9605e2808072ad0ce3c70c0fde363699eb86fd055373e85947747fdc2d1365d3"),
    "phase1_report.json": ("json", "3a170f22e6585209499c984eee7d97071aea8126860dcd76e9a5539586cef73d"),
    "selection_score.json": ("file", "b0b37389826072da56db3a278e2904af28b672ca76f478fbc1267ec88c365a30"),
    "run_summary.json": ("file", "78668c9accb7bb21c46060ac6bdd468eb1490fbd178e15697e749bf66bc7f212"),
}
SOURCE_FILES = (
    "LICENSE", "ml/pyproject.toml", "ml/requirements-inference.txt",
    "ml/v1_release/package_release_v1.py", "ml/v1_release/check_release_v1.py",
    "docs/ml/V1_FinalEvaluation.md",
)


def safe_name(name):
    p = PurePosixPath(name)
    require(isinstance(name, str) and name and not p.is_absolute() and p.as_posix() == name
            and all(part not in (".", "..") for part in p.parts) and "\\" not in name and ":" not in name
            and all(not part.endswith((" ", ".")) for part in p.parts), "Unsafe package path.")
    return name


def validate_manifest(manifest, digest):
    require(canonical_sha256(manifest) == digest, "Release manifest hash differs.")
    require(manifest["version"] == VERSION and manifest["format"] == FORMAT
            and manifest["artifact_manifest_sha256"] == ARTIFACT_PIN
            and manifest["bundle_zip_sha256"] == BUNDLE_ZIP_PIN
            and manifest["evidence_sha256"] == {n: pin for n, (_, pin) in EVIDENCE.items()}
            and manifest["core_contract_version"] == "2.0"
            and manifest["confidence"] is None and manifest["candidate_only"] is True
            and manifest["accepted_findings_enabled"] is False and manifest["absence_enabled"] is False,
            "Release identity or candidate-only policy differs.")
    names = [safe_name(n) for n in manifest["files"]]
    require(MANIFEST not in names and len({n.casefold() for n in names}) == len(names),
            "Duplicate or conflicting release paths.")
    for spec in manifest["files"].values():
        require(set(spec) == {"size_bytes", "sha256"} and type(spec["size_bytes"]) is int
                and spec["size_bytes"] >= 0 and len(spec["sha256"]) == 64
                and all(c in "0123456789abcdef" for c in spec["sha256"]), "Invalid file specification.")


def verify_tree(root, digest):
    """An extracted release: the inventory and every file against the manifest."""
    root = Path(root)
    manifest = read_json(root / MANIFEST)
    validate_manifest(manifest, digest)
    entries = list(root.rglob("*"))
    require(not root.is_symlink() and not any(p.is_symlink() for p in entries), "Linked release path.")
    actual = {p.relative_to(root).as_posix() for p in entries if p.is_file()}
    require(actual == set(manifest["files"]) | {MANIFEST}, "Release file inventory differs.")
    for name, spec in manifest["files"].items():
        require(file_spec(root / name) == spec, f"Release file damaged: {name}")
    return manifest


def verify_zip(path, digest, destination=None):
    """Checks the bytes before anything is extracted. Streams each entry and rejects duplicate,
    linked, directory and encrypted entries."""
    destination = Path(destination) if destination is not None else None
    if destination is not None:
        require(destination.is_dir() and not any(destination.iterdir()), "Extraction destination must be empty.")
    with ZipFile(path) as archive:
        infos = archive.infolist()
        names = [safe_name(info.filename) for info in infos]
        require(len(set(names)) == len(names) == len({n.casefold() for n in names}) and MANIFEST in names,
                "Duplicate or missing ZIP entries.")
        meta = archive.getinfo(MANIFEST)
        require(meta.file_size <= 1024 * 1024, "Oversized release manifest.")
        manifest = json.loads(archive.read(meta).decode("utf-8"))
        validate_manifest(manifest, digest)
        require(set(names) == set(manifest["files"]) | {MANIFEST}, "ZIP inventory differs.")
        for info in infos:  # every header, before any member is created
            require(not info.is_dir() and not stat.S_ISLNK(info.external_attr >> 16)
                    and not (info.flag_bits & 1), "Linked, directory or encrypted ZIP entry.")
            if info.filename != MANIFEST:
                require(info.file_size == manifest["files"][info.filename]["size_bytes"], "ZIP size differs.")
        for info in infos:
            h, size = hashlib.sha256(), 0
            with archive.open(info) as source:
                for block in iter(lambda: source.read(8 * 1024 * 1024), b""):
                    size += len(block)
                    h.update(block)
            if info.filename != MANIFEST:
                require({"size_bytes": size, "sha256": h.hexdigest()} == manifest["files"][info.filename],
                        f"ZIP payload damaged: {info.filename}")
        if destination is not None:
            for info in infos:
                target = destination / info.filename
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output, length=8 * 1024 * 1024)
    return manifest


def unpack_bundle(zip_path, destination):
    """Extracts the trained bundle's zip, which holds exactly the bundle files and no folder."""
    require(file_spec(zip_path)["sha256"] == BUNDLE_ZIP_PIN, "The trained bundle's zip differs from its pin.")
    with ZipFile(zip_path) as archive:
        infos = archive.infolist()
        require(sorted(i.filename for i in infos) == sorted(BUNDLE_FILES | {"manifest.json"}),
                "The trained bundle's zip holds other files than the bundle.")
        require(not any(i.is_dir() or stat.S_ISLNK(i.external_attr >> 16) or i.flag_bits & 1 for i in infos),
                "Linked, directory or encrypted entry in the trained bundle's zip.")
        destination.mkdir(parents=True)
        for info in infos:
            with archive.open(info) as source, (destination / info.filename).open("xb") as output:
                shutil.copyfileobj(source, output, length=8 * 1024 * 1024)


def check_evidence(evidence, bundle_manifest):
    """Every file against its pin, and the files against each other."""
    for name, (kind, pin) in EVIDENCE.items():
        actual = canonical_sha256(read_json(evidence[name])) if kind == "json" else file_spec(evidence[name])["sha256"]
        require(actual == pin, f"Reviewed v1 evidence differs: {name}")
    frozen, report = read_json(evidence["phase1_frozen.json"]), read_json(evidence["phase2_report.json"])
    selection, summary = read_json(evidence["selection_score.json"]), read_json(evidence["run_summary.json"])
    require(frozen["bundle_manifest_sha256"] == ARTIFACT_PIN and frozen["bundle_zip_sha256"] == BUNDLE_ZIP_PIN
            and frozen["report_sha256"] == EVIDENCE["phase1_report.json"][1]
            and frozen["selection_score_sha256"] == EVIDENCE["selection_score.json"][1],
            "The frozen record names another bundle or report.")
    require(report["bundle_manifest_sha256"] == ARTIFACT_PIN and report["status"] == "official_test_complete"
            and report["completed_by_deadline"] is True
            and report["phase1_frozen_sha256"] == EVIDENCE["phase1_frozen.json"][1]
            and report["authors_reference_path_run"] is False, "The phase 2 report is not this bundle's finished test.")
    require(selection["selected_checkpoint"] == bundle_manifest["checkpoint"]
            and selection["within_false_highlight_limit"] is True and selection["training_completed"] is True,
            "The selection score is for another checkpoint.")
    require(summary["status"] == "finished" and summary["zip_sha256"] == BUNDLE_ZIP_PIN
            and summary["bundle_manifest_sha256"] == ARTIFACT_PIN
            and summary["selection_score_sha256"] == EVIDENCE["selection_score.json"][1],
            "The run summary is for another bundle.")


def source_inputs(repo, scratch):
    """Checks every input and returns ({release path: file}, release manifest)."""
    repo, scratch = Path(repo), Path(scratch)
    import clauseanchor_core
    require(Path(clauseanchor_core.__file__).resolve() == (repo / "ml/clauseanchor_core/__init__.py").resolve(),
            "The core is imported from outside this checkout.")
    run, bundle = repo / RUN, scratch / BUNDLE
    unpack_bundle(run / (BUNDLE + ".zip"), bundle)
    bundle_manifest, _, _ = verify_bundle(bundle, ARTIFACT_PIN)
    require(bundle_manifest["files"]["model.safetensors"]["sha256"] == WEIGHTS_PIN, "Wrong trained weights.")
    evidence = {name: run / name for name in EVIDENCE}
    check_evidence(evidence, bundle_manifest)
    files = {name: repo / name for name in SOURCE_FILES}
    files.update({f"ml/clauseanchor_core/{n}": repo / "ml/clauseanchor_core" / n for n in CODE_FILES})
    files.update({f"{ARTIFACT}/{n}": bundle / n for n in (*BUNDLE_FILES, "manifest.json")})
    files.update({f"evidence/{n}": p for n, p in evidence.items()})
    require(all(p.is_file() and not p.is_symlink() for p in files.values()), "Missing or linked release input.")
    manifest = {"version": VERSION, "format": FORMAT, "core_contract_version": "2.0",
                "artifact_manifest_sha256": ARTIFACT_PIN, "bundle_zip_sha256": BUNDLE_ZIP_PIN,
                "evidence_sha256": {n: pin for n, (_, pin) in EVIDENCE.items()},
                "candidate_only": True, "confidence": None, "accepted_findings_enabled": False,
                "absence_enabled": False, "files": {n: file_spec(p) for n, p in sorted(files.items())}}
    return files, manifest


def write_zip(target, manifest, files):
    with ZipFile(target, "w", compression=ZIP_STORED, allowZip64=True) as archive:
        archive.writestr(MANIFEST, json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
        for name, path in sorted(files.items()):
            archive.write(path, name)


def build(repo):
    repo = Path(repo).resolve()
    root = repo / ROOT
    root.mkdir(parents=True, exist_ok=True)
    zip_path, receipt_path = root / ZIP_NAME, root / RECEIPT
    print("Verifying the trained bundle and the reviewed evidence...", flush=True)
    with TemporaryDirectory(prefix=".pending-release-", dir=root) as temporary:
        scratch = Path(temporary)
        files, manifest = source_inputs(repo, scratch / "inputs")
        digest = canonical_sha256(manifest)
        if zip_path.exists() or receipt_path.exists():
            # An existing release is immutable. Verify it and reuse it, or stop.
            require(zip_path.exists() and receipt_path.exists(), "Half a release is on disk. Preserve it.")
            receipt = read_json(receipt_path)
            require(receipt["release_manifest_sha256"] == digest and receipt["version"] == VERSION,
                    "Existing release inputs differ. Preserve the release, do not overwrite it.")
            require(file_spec(zip_path) == receipt["archive"], "Existing release archive differs.")
            verify_zip(zip_path, digest)
            print("Verified the existing release. No rebuild.", flush=True)
            return receipt
        print("Writing the ZIP, with the weights stored uncompressed...", flush=True)
        write_zip(scratch / ZIP_NAME, manifest, files)
        verify_zip(scratch / ZIP_NAME, digest)
        archive = file_spec(scratch / ZIP_NAME)
        require(archive["size_bytes"] < MAX_ASSET_BYTES, "The release asset is over the 2 GiB limit.")
        receipt = {"version": VERSION, "release_manifest_sha256": digest, "archive": archive,
                   "artifact_manifest_sha256": ARTIFACT_PIN, "bundle_zip_sha256": BUNDLE_ZIP_PIN,
                   "cpu_package_check": "pending"}
        write_json(scratch / RECEIPT, receipt)
        os.replace(scratch / ZIP_NAME, zip_path)
        os.replace(scratch / RECEIPT, receipt_path)
    print(f"PASS: release built. Release manifest SHA-256: {digest}", flush=True)
    print(f"ZIP: {zip_path}\nSHA-256: {archive['sha256']}\nSize: {archive['size_bytes']} bytes", flush=True)
    print("The CPU check is still required (check_release_v1.py). Nothing was uploaded.", flush=True)
    return receipt


if __name__ == "__main__":
    build(Path(__file__).resolve().parents[2])
