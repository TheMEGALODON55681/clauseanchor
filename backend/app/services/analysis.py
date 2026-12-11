"""The boundary with Tanishq's core (`clauseanchor_core`): the analyzer factory, the checks on
what comes back, and the app's own definitions over a result.

The backend imports from the core's public package, plus the analyzer and bundle-check modules of
the two model formats, and never a training or inference module. Both analyzers load torch inside
their constructors, so importing this module in stub mode imports none of torch, transformers or
numpy.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Literal, cast

from clauseanchor_core import (
    AnalysisResult,
    AnalyzerProtocol,
    CandidateOnlyAnalyzer,
    StubAnalyzer,
    text_digest,
    validate_result,
)
from clauseanchor_core.analyzer_v1 import CandidateOnlyAnalyzerV1
from clauseanchor_core.artifacts import read_json
from clauseanchor_core.artifacts import verify_bundle as verify_v0_bundle
from clauseanchor_core.artifacts_v1 import FORMAT as V1_FORMAT
from clauseanchor_core.artifacts_v1 import verify_bundle as verify_v1_bundle

from app.config import STUB_FIXTURE_DIR, Settings
from app.parsing.model import ParsedDocument

Scope = Literal["india_review", "unspecified"]  # the core's own jurisdiction scopes

_CORE_MODE = {"sample": "stub", "real": "real"}

V0_FORMAT = "clauseanchor-candidate-only-v0"  # the core names v1's format and not v0's


def _bundle_format(directory: Path) -> object:
    """The `format` field of the bundle's manifest, read only to choose the loader. The loader
    checks the digest, the format and every file again."""
    manifest = read_json(directory / "manifest.json")
    return manifest.get("format") if isinstance(manifest, dict) else None


def verified_analyzer_class(directory: Path, digest: str) -> type:
    """Checks the bundle with the verifier of its own format, against the manifest digest that the
    operator supplied, and returns the analyzer class of that format. Raises ValueError for any
    other format and for a digest or a file that does not match. The image build calls it too."""
    bundle_format = _bundle_format(directory)
    if bundle_format == V0_FORMAT:
        verify_v0_bundle(directory, digest)
        return CandidateOnlyAnalyzer
    if bundle_format == V1_FORMAT:
        verify_v1_bundle(directory, digest)
        return CandidateOnlyAnalyzerV1
    raise ValueError("the model bundle is not in a format this app can run")


def build_analyzer(settings: Settings) -> AnalyzerProtocol:
    """The one analyzer of this process. It never falls back from real to the stub: a real run
    whose bundle fails to load raises, and `/ready` says so. The bundle's format picks the
    analyzer, so going from v1 back to v0 is a change of the directory and the digest."""
    if settings.analyzer == "stub":
        return StubAnalyzer(STUB_FIXTURE_DIR)
    if settings.artifacts_dir is None or settings.artifacts_sha256 is None:
        raise ValueError("the real analyzer needs its artifacts directory and manifest digest")
    directory, digest = settings.artifacts_dir, settings.artifacts_sha256
    analyzer_class = verified_analyzer_class(directory, digest)
    return analyzer_class(directory, expected_manifest_sha256=digest, device="cpu", batch_size=1)


def sample_refusal(
    analyzer: AnalyzerProtocol, parsed: ParsedDocument, category_ids: Collection[str]
) -> str | None:
    """Sample mode runs the stub, which takes only its own fixture text and its own categories
    (D7). The error code of the refusal, or None."""
    stub = cast(StubAnalyzer, analyzer)
    if parsed.text_sha256 != text_digest(stub.source_text):
        return "SAMPLE_MODE_ONLY"
    if not set(category_ids) <= set(stub.category_ids):
        return "VALIDATION_ERROR"
    return None


def check_result(
    result: AnalysisResult,
    *,
    parsed: ParsedDocument,
    document_id: str,
    requested: Sequence[str],
    mode: Literal["sample", "real"],
) -> None:
    """What a result must pass before the store takes it. Raises ValueError, and the caller logs
    the class and never the message. The core's `validate_result` checks spans, counts and the
    states against each other. The rest ties the result to this document, this mode and this
    request, so a stub result can never pass as a real one."""
    validate_result(result, parsed.source_text)
    if result.doc_id != document_id or result.mode != _CORE_MODE[mode]:
        raise ValueError("the result is for another document or another mode")
    if sorted(c.category_id for c in result.categories) != sorted(requested):
        raise ValueError("the result does not answer the categories that were asked for")
    if parsed.coverage.partial and any(c.status == "absent" for c in result.categories):
        # The parser says text may be missing, so nothing may read "not found" (ParserContract.md)
        raise ValueError("a partial parse cannot support an absent decision")


def processing_complete(parsed: ParsedDocument, result: AnalysisResult) -> bool:
    """API.md section 10. True only when the parse left nothing out and every requested category
    finished its search. A cancelled or timed-out job has no result, so it never gets here."""
    return not parsed.coverage.partial and all(c.search_complete for c in result.categories)


def decisions_resolved(result: AnalysisResult) -> int:
    """API.md section 10. An accepted decision is `found` or `absent`. An abstention or an
    unavailable category is not resolved."""
    return sum(c.status in ("found", "absent") for c in result.categories)
