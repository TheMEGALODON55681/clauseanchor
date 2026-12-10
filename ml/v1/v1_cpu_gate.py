"""The declared CPU gate: three categories of one fixed dev_select document.

Run: python ml/v1/v1_cpu_gate.py --v0 <v0 bundle dir> --arm A=<dir>:<digest> --arm B=<dir>:<digest>
One process per bundle and thread setting, v0 in the same session. One untimed
run, then the median of three. Peak memory and the 2-thread timing are recorded
and not gated; the report names the memory measure it used.
"""

import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time

from v1_common import CONFIG, characters, frozen_bundle, require

GATE = CONFIG["cpu_gate"]


def gate_document():
    groups = sorted(frozen_bundle()["dev_select.json"]["groups"], key=lambda g: (characters(g), g["group_id"]))
    group = groups[len(groups) // 2]
    texts = [p["context"] for p in group["paragraphs"]]
    require(group["group_id"] == GATE["document_group_id"] and characters(group) == GATE["document_characters"]
            and [hashlib.sha256(t.encode()).hexdigest() for t in texts] == GATE["document_context_sha256"]
            and len(texts) == 1, "The gate document differs from the declaration.")
    return texts[0]


def peak_memory():
    """(GiB, name of the measure): peak resident set on Linux, peak working set on Windows."""
    if sys.platform != "win32":
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024**2, "ru_maxrss"
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    *((name, ctypes.c_size_t) for name in (
                        "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                        "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage"))]

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    counters = Counters()
    counters.cb = ctypes.sizeof(Counters)
    require(kernel32.K32GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb),
            "GetProcessMemoryInfo failed.")
    return counters.PeakWorkingSetSize / 1024**3, "PeakWorkingSetSize"


def worker(bundle, digest, threads):
    import torch
    from clauseanchor_core import AnalysisContext, CandidateOnlyAnalyzer, text_digest
    from clauseanchor_core.analyzer_v1 import CandidateOnlyAnalyzerV1
    from clauseanchor_core.artifacts import read_json
    text = gate_document()
    if threads:
        torch.set_num_threads(threads)
    v1 = read_json(Path(bundle) / "manifest.json")["format"] == "clauseanchor-candidate-only-v1"
    analyzer = (CandidateOnlyAnalyzerV1 if v1 else CandidateOnlyAnalyzer)(
        bundle, expected_manifest_sha256=digest, device="cpu", batch_size=1)
    arguments = {"doc_id": "cpu-gate", "text_sha256": text_digest(text), "category_ids": GATE["categories"],
                 "context": AnalysisContext()}
    analyzer.analyze(text, **arguments)
    seconds = []
    for _ in range(3):
        started = time.perf_counter()
        result = analyzer.analyze(text, **arguments)
        seconds.append(time.perf_counter() - started)
    peak, measure = peak_memory()
    print("WORKER " + json.dumps({
        "seconds": seconds, "median_seconds": statistics.median(seconds),
        "windows": {c.category_id: c.windows_total for c in result.categories},
        "threads": torch.get_num_threads(), "peak_memory_gib": round(peak, 2), "peak_memory_measure": measure}))


def measure(bundle, digest, threads):
    command = [sys.executable, str(Path(__file__)), "--worker", str(bundle), digest, str(threads)]
    output = subprocess.run(command, check=True, capture_output=True, text=True).stdout
    return json.loads(next(line for line in output.splitlines() if line.startswith("WORKER "))[7:])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v0", help="directory of the released v0 bundle")
    parser.add_argument("--arm", action="append", default=[], help="A=<bundle dir>:<manifest sha256>")
    parser.add_argument("--report", help="where to write the JSON result")
    parser.add_argument("--worker", nargs=3, metavar=("BUNDLE", "DIGEST", "THREADS"))
    args = parser.parse_args()
    if args.worker:
        worker(args.worker[0], args.worker[1], int(args.worker[2]))
        return
    require(bool(args.v0 and args.arm), "Give --v0 and at least one --arm.")
    bundles = {"v0": (args.v0, CONFIG["baseline_v0"]["artifact_manifest_sha256"])}
    for item in args.arm:
        arm, _, rest = item.partition("=")
        directory, _, digest = rest.rpartition(":")
        require(arm in CONFIG["arms"] and directory, "Write --arm as A=<bundle dir>:<manifest sha256>.")
        bundles[arm] = (directory, digest)
    # 0 keeps torch's default thread count; the Azure replica has 2.
    results = {f"threads_{t or 'default'}": {name: measure(*bundle, t) for name, bundle in bundles.items()}
               for t in (0, 2)}
    for rows in results.values():
        for name, row in rows.items():
            row["ratio_to_v0"] = round(row["median_seconds"] / rows["v0"]["median_seconds"], 3)
    limit = GATE["ratio_to_v0_at_most"]
    # Gate on the unrounded times; round only what is printed.
    verdict = {name: row["median_seconds"] <= limit * results["threads_default"]["v0"]["median_seconds"]
               for name, row in results["threads_default"].items() if name != "v0"}
    for rows in results.values():
        for row in rows.values():
            row["seconds"] = [round(s, 3) for s in row["seconds"]]
            row["median_seconds"] = round(row["median_seconds"], 3)
    report = {"ratio_to_v0_at_most": limit, "within_gate": verdict,
              "bundle_manifest_sha256": {n: d for n, (_, d) in bundles.items()}, **results}
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
