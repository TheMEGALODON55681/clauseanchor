"""The analyzer factory, and the promise that stub mode loads no model library."""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from clauseanchor_core import StubAnalyzer, read_exact_text
from clauseanchor_core.artifacts import canonical_sha256

from app.config import STUB_FIXTURE_DIR, Settings
from app.services import analysis

BACKEND = Path(__file__).parents[1]
DIGEST = "cd" * 32


def test_stub_mode_builds_the_stub_from_the_core_fixture() -> None:
    analyzer = analysis.build_analyzer(Settings())
    assert isinstance(analyzer, StubAnalyzer)
    assert analyzer.source_text == read_exact_text(STUB_FIXTURE_DIR / "sample_contract.txt")


def write_manifest(directory: Path, manifest: object) -> str:
    """Writes manifest.json and returns its canonical digest, the way the core computes it."""
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return canonical_sha256(manifest)


class Stand:
    """Stand-ins for the two analyzers and their verifiers. Each records what the factory did, and
    no weights, torch or tokenizer file is touched."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.built: list[tuple[str, object, dict[str, object]]] = []
        self.verified: list[tuple[str, object, object]] = []
        for label, class_name, verifier in (
            ("v0", "CandidateOnlyAnalyzer", "verify_v0_bundle"),
            ("v1", "CandidateOnlyAnalyzerV1", "verify_v1_bundle"),
        ):
            monkeypatch.setattr(analysis, class_name, self._analyzer(label))
            monkeypatch.setattr(analysis, verifier, self._verifier(label))

    def _analyzer(self, label: str) -> type:
        built = self.built

        class Analyzer:
            def __init__(self, artifact_dir: object, **kwargs: object) -> None:
                built.append((label, artifact_dir, kwargs))

        return Analyzer

    def _verifier(self, label: str):
        def verify(directory: object, digest: object) -> None:
            self.verified.append((label, directory, digest))

        return verify


@pytest.mark.parametrize(
    ("bundle_format", "label"), [(analysis.V0_FORMAT, "v0"), (analysis.V1_FORMAT, "v1")]
)
def test_real_mode_builds_the_analyzer_of_the_bundles_format_on_cpu_with_the_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bundle_format: str, label: str
) -> None:
    stand = Stand(monkeypatch)
    digest = write_manifest(tmp_path, {"format": bundle_format})
    settings = Settings(analyzer="real", artifacts_dir=tmp_path, artifacts_sha256=digest)
    analyzer = analysis.build_analyzer(settings)
    assert type(analyzer).__name__ == "Analyzer"
    # Only the matching verifier ran, and it ran before the analyzer was built
    assert stand.verified == [(label, tmp_path, digest)]
    assert stand.built == [
        (label, tmp_path, {"expected_manifest_sha256": digest, "device": "cpu", "batch_size": 1})
    ]


@pytest.mark.parametrize(
    "manifest",
    [
        {"format": "clauseanchor-candidate-only-v2"},
        {"format": "clauseanchor-candidate-only-v0 "},
        {"format": None},
        {"format": 0},
        {"no_format": True},
        ["clauseanchor-candidate-only-v1"],
        "clauseanchor-candidate-only-v1",
    ],
)
def test_a_bundle_in_any_other_format_is_refused_before_a_check_or_a_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manifest: object
) -> None:
    stand = Stand(monkeypatch)
    # The digest is the right one: the refusal is about the format and not about the digest
    digest = write_manifest(tmp_path, manifest)
    with pytest.raises(ValueError, match="format"):
        analysis.build_analyzer(
            Settings(analyzer="real", artifacts_dir=tmp_path, artifacts_sha256=digest)
        )
    assert stand.verified == []
    assert stand.built == []


def test_a_manifest_that_is_not_json_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stand = Stand(monkeypatch)
    (tmp_path / "manifest.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        analysis.build_analyzer(
            Settings(analyzer="real", artifacts_dir=tmp_path, artifacts_sha256=DIGEST)
        )
    assert stand.built == []


@pytest.mark.parametrize("bundle_format", [analysis.V0_FORMAT, analysis.V1_FORMAT])
def test_a_wrong_digest_is_refused_by_the_core_verifier_and_nothing_is_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bundle_format: str
) -> None:
    """The real verifiers read the digest before any weight file, so no weights are needed."""
    built: list[object] = []
    monkeypatch.setattr(analysis, "CandidateOnlyAnalyzer", lambda *a, **k: built.append(a))
    monkeypatch.setattr(analysis, "CandidateOnlyAnalyzerV1", lambda *a, **k: built.append(a))
    write_manifest(tmp_path, {"format": bundle_format})
    with pytest.raises(ValueError, match="digest"):
        analysis.build_analyzer(
            Settings(analyzer="real", artifacts_dir=tmp_path, artifacts_sha256=DIGEST)
        )
    assert built == []


@pytest.mark.parametrize("bundle_format", [analysis.V0_FORMAT, analysis.V1_FORMAT])
def test_a_right_digest_on_a_bundle_that_fails_the_core_checks_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bundle_format: str
) -> None:
    """A manifest that names a known format and has its own digest, but no files, no arm and no
    checkpoint: the real verifier of that format refuses it, and the analyzer is not built."""
    built: list[object] = []
    monkeypatch.setattr(analysis, "CandidateOnlyAnalyzer", lambda *a, **k: built.append(a))
    monkeypatch.setattr(analysis, "CandidateOnlyAnalyzerV1", lambda *a, **k: built.append(a))
    digest = write_manifest(tmp_path, {"format": bundle_format, "contract_version": "2.0"})
    with pytest.raises(ValueError):
        analysis.build_analyzer(
            Settings(analyzer="real", artifacts_dir=tmp_path, artifacts_sha256=digest)
        )
    assert built == []


@pytest.mark.parametrize("missing", ["artifacts_dir", "artifacts_sha256"])
def test_real_mode_with_incomplete_settings_fails_and_never_builds_the_stub(
    tmp_path: Path, missing: str
) -> None:
    fields = {"artifacts_dir": tmp_path, "artifacts_sha256": DIGEST}
    fields[missing] = None  # type: ignore[assignment]
    with pytest.raises(ValueError):
        analysis.build_analyzer(Settings(analyzer="real", **fields))  # type: ignore[arg-type]


def test_a_directory_that_is_not_a_bundle_fails_and_is_not_replaced_by_the_stub(
    tmp_path: Path,
) -> None:
    # The core checks the manifest before it reaches any model code, so this needs no torch
    with pytest.raises(OSError):
        analysis.build_analyzer(
            Settings(analyzer="real", artifacts_dir=tmp_path, artifacts_sha256=DIGEST)
        )


def test_the_core_and_the_app_in_stub_mode_import_no_model_library() -> None:
    code = textwrap.dedent(
        """
        import json, sys, time
        import clauseanchor_core
        from fastapi.testclient import TestClient
        from app.config import Settings
        from app.main import create_app

        with TestClient(create_app(Settings())) as client:
            end = time.monotonic() + 60
            while client.get("/api/v1/ready").status_code != 200:
                if time.monotonic() > end:
                    raise SystemExit("never ready")
                time.sleep(0.05)
            state = client.app.state.analysis_queue.state
        banned = ("torch", "transformers", "numpy")
        print(json.dumps({"state": state, "loaded": [m for m in banned if m in sys.modules]}))
        """
    )
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=180
    )
    assert done.returncode == 0
    assert json.loads(done.stdout.splitlines()[-1]) == {"state": "ok", "loaded": []}
