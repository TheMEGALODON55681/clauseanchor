"""v1 candidate-only analyzer. As v0, except questions are never cut.

_analyze follows analyzer.py, which cannot be edited: v0's bundle records its digest.
"""

from itertools import islice
from pathlib import Path
from threading import Lock

from .analyzer import CandidateOnlyAnalyzer, _source_view
from .artifacts import canonical_sha256, require, runtime_versions
from .artifacts_v1 import verify_bundle
from .contract import (
    CONTRACT_VERSION, AnalysisCancelled, AnalysisResult, CategoryResult,
    ClauseFinding, ProgressEvent, Span, text_digest, validate_result,
)


class CandidateOnlyAnalyzerV1(CandidateOnlyAnalyzer):
    """Same protocol and limits as v0; analyze() and its lock are inherited."""

    def __init__(self, artifact_dir, *, expected_manifest_sha256, device="cpu",
                 batch_size=1, max_windows_per_category=None):
        require(type(batch_size) is int and batch_size > 0, "Invalid batch_size.")
        require(max_windows_per_category is None or (type(max_windows_per_category) is int
                and max_windows_per_category >= 0), "Invalid work limit.")
        root = Path(artifact_dir)
        manifest, catalogue, questions = verify_bundle(root, expected_manifest_sha256)
        self.runtime = runtime_versions()
        from tokenizers import Tokenizer
        from ._inference_v1 import FeatureTokenizer, TorchBackendV1
        self._tokenizer = FeatureTokenizer(Tokenizer.from_file(str(root / "tokenizer.json")), manifest["arm"])
        self._backend = TorchBackendV1(root, manifest["arm"], device)
        self._manifest = manifest
        self._manifest_sha256 = expected_manifest_sha256
        self._questions = questions
        self.category_ids = tuple(row["id"] for row in catalogue["categories"])
        self.inference_category_ids = tuple(questions)
        self.batch_size = batch_size
        self.max_windows_per_category = max_windows_per_category
        self.device = device
        self._lock = Lock()

    def _analyze(self, source, doc_id, digest, category_ids, context, progress, cancelled):
        from ._inference_v1 import disjoint_candidates, window_candidates
        import numpy as np

        def check_cancelled():
            if cancelled and cancelled():
                raise AnalysisCancelled("Analysis cancelled by caller; no completed result returned.")

        require(isinstance(source, str) and isinstance(doc_id, str) and doc_id, "Invalid source/doc_id.")
        require(digest == text_digest(source), "Caller text hash mismatch.")
        require(category_ids and all(isinstance(c, str) and c for c in category_ids)
                and len(set(category_ids)) == len(category_ids), "Request unique, nonempty category IDs.")
        require(all(c in self.category_ids for c in category_ids), "Unknown catalogue category.")
        check_cancelled()
        view, decorations = _source_view(source, context)
        warnings = [*context.warnings, "experimental_candidate_only_unvalidated",
                    "bounded_candidate_generation_not_exhaustive", "rules_and_retrieval_not_run"]
        if not context.parser_complete:
            warnings.append("parser_incomplete")
        if decorations:
            warnings.append("decorations_masked_same_source_coordinates")
        # Whitespace-only input is unavailable; do not call it an absent document.
        active = [c for c in category_ids if c in self._questions and view.strip()]
        raw, offsets = self._tokenizer.context(view) if active else (None, None)
        totals = {c: self._tokenizer.window_count(raw, self._questions[c]) for c in active}
        total, done, results = sum(totals.values()), 0, []
        check_cancelled()
        if progress:
            progress(ProgressEvent("inference", 0, total))
        for cat in category_ids:
            check_cancelled()
            if cat not in active:
                reason = "unsupported_india_extension" if cat not in self._questions else "no_analyzable_text"
                results.append(CategoryResult(cat, "unavailable", None, reason, False, 0, 0, 0))
                continue
            n = totals[cat]
            limit = n if self.max_windows_per_category is None else min(n, self.max_windows_per_category)
            windows = iter(self._tokenizer.windows(raw, offsets, self._questions[cat]))
            candidates, completed = [], 0
            while completed < limit:
                check_cancelled()
                rows = list(islice(windows, min(self.batch_size, limit - completed)))
                require(bool(rows), "Tokenizer returned fewer windows than planned.")
                starts, ends = self._backend.predict([r[1] for r in rows])
                require(starts.shape == ends.shape == (len(rows), 512), "Invalid inference batch shape.")
                for j, (_, window, _) in enumerate(rows):
                    row = completed + j
                    seq = np.array([-1 if s is None else s for s in window.sequence_ids])
                    candidates.extend(window_candidates(starts[j], ends[j], seq,
                        np.asarray(window.offsets), view, row, row > 0, row < n - 1))
                completed += len(rows)
                done += len(rows)
                if progress:
                    progress(ProgressEvent("inference", done, total))
                check_cancelled()
            # Filter decoration-crossing intervals without splitting/merging or relocating.
            crossing = [c for c in candidates if c["margin"] > 0 and any(
                c["start"] < b and c["end"] > a for a, b in decorations)]
            clean = [c for c in candidates if not any(c["start"] < b and c["end"] > a
                                                     for a, b in decorations)]
            selected = disjoint_candidates(clean)
            issues = []
            if completed < n:
                issues.append("window_limit")
            if any(c["boundary_review"] for c in selected):
                issues.append("boundary_review")
            if crossing:
                issues.append("decoration_crossing_candidate_omitted")
            warnings.extend(f"{issue}:{cat}" for issue in issues)
            clauses = [ClauseFinding(
                id=canonical_sha256([digest, doc_id, cat, c["start"], c["end"]]), category_id=cat,
                span=Span(doc_id, digest, c["start"], c["end"], source[c["start"]:c["end"]]),
                status="review_candidate", confidence=None, confidence_band="unvalidated",
                calibration_scope="unvalidated", origin="model") for c in selected]
            complete = context.parser_complete and not issues
            reason = ("unvalidated_model" if complete else "processing_incomplete_unvalidated")
            if completed == 0:
                reason = "window_limit_not_processed"
            results.append(CategoryResult(cat, "abstained" if completed else "unavailable", None,
                                          reason, complete, completed, n, len(clauses), clauses))
        check_cancelled()
        result = AnalysisResult(CONTRACT_VERSION, doc_id, digest, self._manifest_sha256,
                                "real", results, list(dict.fromkeys(warnings)))
        validate_result(result, source)
        return result
