"""Shared paths and identities for the v1 pipeline.

v0's modules in ml/scripts are imported, never edited: v0's identities hash them.
"""

import hashlib
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[2]
for _path in (REPO / "ml", REPO / "ml/scripts", REPO / "ml/v1"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from audit_cuad_questions import require  # noqa: E402, F401 (re-exported)
from check_cuad_families import canonical_sha256, read_json  # noqa: E402, F401 (re-exported)
from freeze_cuad_splits import FROZEN_DIR, build_bundle, validate_saved_bundle, verified_inputs  # noqa: E402

BASE = "data/processed/cuad"
CONFIG = read_json(REPO / "ml/configs/cuad_v1_experiment.json")


def code_sha256(*paths):
    """LF-normalised digests of repository files, as v0 recorded its producers."""
    return {p: hashlib.sha256((REPO / p).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for p in paths}


def frozen_bundle(repo=REPO):
    """The four partitions, rebuilt from source and checked against the freeze."""
    return validate_saved_bundle(repo / FROZEN_DIR, build_bundle(*verified_inputs(repo)))


def characters(group):
    return sum(len(p["context"]) for p in group["paragraphs"])
