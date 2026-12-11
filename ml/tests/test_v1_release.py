"""The 5-D6 release packaging: the manifest and ZIP checks on tiny made-up files, and the real
inputs when the run folder is on disk (it is gitignored, so those tests skip on a fresh clone)."""

import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

REPO = Path(__file__).resolve().parents[2]
for path in (REPO / "ml", REPO / "ml/v1_release"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import package_release_v1 as pkg  # noqa: E402

RUN = REPO / pkg.RUN


def release(directory, payloads, **changes):
    """Writes the files, packs them and returns (zip path, manifest, digest)."""
    directory = Path(directory)
    files = {}
    for name, data in payloads.items():
        files[name] = directory / "src" / name
        files[name].parent.mkdir(parents=True, exist_ok=True)
        files[name].write_bytes(data)
    manifest = {"version": pkg.VERSION, "format": pkg.FORMAT, "core_contract_version": "2.0",
                "artifact_manifest_sha256": pkg.ARTIFACT_PIN, "bundle_zip_sha256": pkg.BUNDLE_ZIP_PIN,
                "evidence_sha256": {n: pin for n, (_, pin) in pkg.EVIDENCE.items()},
                "candidate_only": True, "confidence": None, "accepted_findings_enabled": False,
                "absence_enabled": False,
                "files": {n: pkg.file_spec(p) for n, p in sorted(files.items())}}
    manifest.update(changes)
    target = directory / "release.zip"
    pkg.write_zip(target, manifest, files)
    return target, manifest, pkg.canonical_sha256(manifest)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.payloads = {"a.txt": b"one", "models/b/c.bin": b"two"}

    def test_a_good_release_verifies_and_extracts(self):
        target, manifest, digest = release(self.tmp.name, self.payloads)
        self.assertEqual(pkg.verify_zip(target, digest), manifest)
        out = Path(self.tmp.name) / "out"
        out.mkdir()
        pkg.verify_zip(target, digest, out)
        self.assertEqual(pkg.verify_tree(out, digest), manifest)
        # an extraction folder that is not empty is refused
        with self.assertRaises(ValueError):
            pkg.verify_zip(target, digest, out)

    def test_a_wrong_digest_is_refused(self):
        target, _, digest = release(self.tmp.name, self.payloads)
        with self.assertRaisesRegex(ValueError, "hash differs"):
            pkg.verify_zip(target, "0" * 64)

    def test_identity_and_policy_changes_are_refused(self):
        for change in ({"version": "other"}, {"confidence": 0.5}, {"candidate_only": False},
                       {"accepted_findings_enabled": True}, {"absence_enabled": True},
                       {"artifact_manifest_sha256": "0" * 64}, {"bundle_zip_sha256": "0" * 64},
                       {"evidence_sha256": {}}, {"format": "clauseanchor-candidate-only-v0"}):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as d:
                target, _, digest = release(d, self.payloads, **change)
                with self.assertRaisesRegex(ValueError, "identity"):
                    pkg.verify_zip(target, digest)

    def test_unsafe_and_clashing_paths_are_refused(self):
        for name in ("../x", "/abs", "a\\b", "c:x", "dir/.", "trailing."):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as d:
                _, manifest, _ = release(d, {"ok.txt": b"x"})
                manifest["files"][name] = manifest["files"].pop("ok.txt")
                with self.assertRaises(ValueError):
                    pkg.validate_manifest(manifest, pkg.canonical_sha256(manifest))
        _, manifest, _ = release(self.tmp.name, {"A.txt": b"1", "a.txt": b"2"})
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            pkg.validate_manifest(manifest, pkg.canonical_sha256(manifest))

    def test_a_damaged_extra_or_resized_entry_is_refused(self):
        target, manifest, digest = release(self.tmp.name, self.payloads)
        for label, mutate, message in (
            ("damaged", lambda z: z.writestr("a.txt", b"ONE"), "damaged"),
            ("resized", lambda z: z.writestr("a.txt", b"longer"), "size differs"),
            ("extra", lambda z: z.writestr("extra.txt", b"x"), "inventory differs"),
        ):
            with self.subTest(label), tempfile.TemporaryDirectory() as d:
                bad = Path(d) / "bad.zip"
                with ZipFile(target) as src, ZipFile(bad, "w") as out:
                    out.writestr(pkg.MANIFEST, src.read(pkg.MANIFEST))
                    for n in manifest["files"]:
                        if not (n == "a.txt" and label != "extra"):
                            out.writestr(n, src.read(n))
                    mutate(out)
                with self.assertRaisesRegex(ValueError, message):
                    pkg.verify_zip(bad, digest)
        # an entry that is missing
        bad = Path(self.tmp.name) / "missing.zip"
        with ZipFile(target) as src, ZipFile(bad, "w") as out:
            out.writestr(pkg.MANIFEST, src.read(pkg.MANIFEST))
            out.writestr("a.txt", b"one")
        with self.assertRaisesRegex(ValueError, "inventory differs"):
            pkg.verify_zip(bad, digest)

    def test_an_extracted_tree_with_a_changed_or_extra_file_is_refused(self):
        target, _, digest = release(self.tmp.name, self.payloads)
        out = Path(self.tmp.name) / "out"
        out.mkdir()
        pkg.verify_zip(target, digest, out)
        (out / "a.txt").write_bytes(b"ONE")
        with self.assertRaisesRegex(ValueError, "damaged"):
            pkg.verify_tree(out, digest)
        (out / "a.txt").write_bytes(b"one")
        (out / "stray.txt").write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "inventory differs"):
            pkg.verify_tree(out, digest)

    def test_a_zip_that_is_not_the_pinned_bundle_is_not_unpacked(self):
        fake = Path(self.tmp.name) / "bundle.zip"
        with ZipFile(fake, "w") as z:
            z.writestr("manifest.json", "{}")
        with self.assertRaisesRegex(ValueError, "pin"):
            pkg.unpack_bundle(fake, Path(self.tmp.name) / "dest")
        self.assertFalse((Path(self.tmp.name) / "dest").exists())


@unittest.skipUnless((RUN / (pkg.BUNDLE + ".zip")).is_file(), "the v1 run folder is not on disk")
class RealInputTests(unittest.TestCase):
    def test_the_real_inputs_pass_every_pin_and_make_the_declared_release(self):
        with tempfile.TemporaryDirectory() as d:
            files, manifest = pkg.source_inputs(REPO, Path(d) / "inputs")
            self.assertEqual(set(files), set(manifest["files"]))
            self.assertIn(f"{pkg.ARTIFACT}/model.safetensors", files)
            self.assertIn(f"{pkg.ARTIFACT}/manifest.json", files)
            self.assertEqual({n for n in files if n.startswith("evidence/")},
                             {f"evidence/{n}" for n in pkg.EVIDENCE})
            self.assertIn("docs/ml/V1_FinalEvaluation.md", files)
            for name in pkg.CODE_FILES:
                self.assertIn(f"ml/clauseanchor_core/{name}", files)
            self.assertEqual(manifest["files"][f"{pkg.ARTIFACT}/model.safetensors"]["sha256"], pkg.WEIGHTS_PIN)

    def test_evidence_that_names_another_bundle_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            evidence = {n: RUN / n for n in pkg.EVIDENCE}
            bundle_manifest = {"checkpoint": "checkpoint-000020"}
            pkg.check_evidence(evidence, bundle_manifest)
            with self.assertRaisesRegex(ValueError, "another checkpoint"):
                pkg.check_evidence(evidence, {"checkpoint": "checkpoint-000022"})
            changed = dict(evidence)
            changed["run_summary.json"] = Path(d) / "run_summary.json"
            changed["run_summary.json"].write_bytes((RUN / "run_summary.json").read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "run_summary.json"):
                pkg.check_evidence(changed, bundle_manifest)


if __name__ == "__main__":
    unittest.main()
