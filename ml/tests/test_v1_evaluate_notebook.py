"""The Kaggle evaluation notebook: it parses, and it refuses to start where it should.

Standard library only. The model run is a stand-in, so no model files and no GPU are needed.
"""

import ast
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest

REPO = Path(__file__).resolve().parents[2]
CELLS = json.loads((REPO / "ml/notebooks/evaluate_v1_kaggle.ipynb").read_text(encoding="utf-8"))["cells"]
CODE = {cell["id"]: "".join(cell["source"]) for cell in CELLS if cell["cell_type"] == "code"}
SHA = "a" * 40


def file_sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def quiet(source, space):
    with redirect_stdout(io.StringIO()):
        exec(source, space)


def namespace(**values):
    base = {"PHASE": 1, "REPO_SHA": SHA, "PHASE1_FROZEN_SHA256": "", "CONTINUE_RUN": False}
    return {**base, **values}


def refused(cell, space, pattern):
    with tempfile.TemporaryDirectory() as folder:
        space = {"INPUT": Path(folder), **space}
        with unittest.TestCase().assertRaisesRegex(RuntimeError, pattern):
            exec(CODE[cell], space)


class NotebookTests(unittest.TestCase):
    def test_cells_compile_and_hold_no_output(self):
        for name, source in CODE.items():
            compile(source, name, "exec")
        for cell in CELLS:
            if cell["cell_type"] == "code":
                self.assertEqual((cell["outputs"], cell["execution_count"]), ([], None))

    def test_the_first_cell_holds_the_pins_and_they_start_unset(self):
        pin = CODE["pin"]
        self.assertRegex(pin, re.compile(r"^PHASE = 1$", re.MULTILINE))
        self.assertRegex(pin, re.compile(r'^REPO_SHA = ""$', re.MULTILINE))
        self.assertRegex(pin, re.compile(r'^PHASE1_FROZEN_SHA256 = ""$', re.MULTILINE))
        self.assertRegex(pin, re.compile(r"^CONTINUE_RUN = False$", re.MULTILINE))

    def test_no_commit_means_nothing_runs(self):
        refused("checks", namespace(REPO_SHA=""), "REPO_SHA")
        refused("checks", namespace(REPO_SHA="abc"), "REPO_SHA")

    def test_phase_2_without_the_frozen_hash_never_reaches_the_test(self):
        for value in ("", "A" * 64, "a" * 63):
            refused("checks", namespace(PHASE=2, PHASE1_FROZEN_SHA256=value), "PHASE1_FROZEN_SHA256")
        refused("checks", namespace(PHASE=3), "PHASE must be 1 or 2")

    def test_the_bundle_zip_must_be_there_once_and_match(self):
        def space(folder, phase=1, frozen=""):
            return {"INPUT": Path(folder), "PHASE": phase, "PHASE1_FROZEN_SHA256": frozen, "glob": __import__("glob"),
                    "Path": Path, "file_sha256": file_sha256}

        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(RuntimeError, "Found 0"):
                quiet(CODE["inputs-check"], space(folder))
            (Path(folder) / "a").mkdir()
            (Path(folder) / "a/clauseanchor_candidate_v1_a.zip").write_bytes(b"not the bundle")
            with self.assertRaisesRegex(RuntimeError, "not the training run"):
                quiet(CODE["inputs-check"], space(folder))
            # With the pin swapped for this file's hash, the frozen record is the next thing checked.
            source = CODE["inputs-check"].replace(
                re.search(r'BUNDLE_ZIP_SHA256 = "([0-9a-f]{64})"', CODE["inputs-check"]).group(1),
                file_sha256(Path(folder) / "a/clauseanchor_candidate_v1_a.zip"))
            quiet(source, space(folder))
            with self.assertRaisesRegex(RuntimeError, "Found 0 copies of phase1_frozen"):
                exec(source, space(folder, 2, "b" * 64))
            (Path(folder) / "phase1_frozen.json").write_text("{}")
            with self.assertRaisesRegex(RuntimeError, "not the record whose SHA-256 is pinned"):
                exec(source, space(folder, 2, "b" * 64))
            quiet(source, space(folder, 2, file_sha256(Path(folder) / "phase1_frozen.json")))

    def test_an_attached_paused_run_needs_continue_run(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "input/earlier/v1_eval/dev_cal").mkdir(parents=True)
            (root / "input/earlier/v1_eval/dev_cal/000000.json").write_text("{}")

            def space(**values):
                return {"INPUT": root / "input", "RECORDS": root / "out/v1_eval", "glob": __import__("glob"),
                        "Path": Path, "shutil": shutil, "CONTINUE_RUN": False, **values}

            with self.assertRaisesRegex(RuntimeError, "paused run is attached"):
                exec(CODE["earlier-session"], space())
            with self.assertRaisesRegex(RuntimeError, "Found 0"):
                exec(CODE["earlier-session"], space(INPUT=root / "nothing", CONTINUE_RUN=True))
            quiet(CODE["earlier-session"], space(CONTINUE_RUN=True))
            self.assertTrue((root / "out/v1_eval/dev_cal/000000.json").exists())

    def test_the_run_command_carries_the_frozen_record_only_in_phase_2(self):
        def command(phase):
            seen = []
            space = {"PY": "py", "PHASE": phase, "ZIP": "z.zip", "RECORDS": "r", "SCRATCH": Path("s"), "WORKING": "w",
                     "FROZEN": "f.json", "PHASE1_FROZEN_SHA256": "c" * 64, "LIMIT": 0, "REPO": ".",
                     "run": lambda *args, **kw: seen.append(args) or 0}
            exec(CODE["evaluate"], space)
            return [str(a) for a in seen[0]]

        one, two = command(1), command(2)
        self.assertNotIn("--frozen", one)
        self.assertEqual((two[two.index("--frozen") + 1], two[two.index("--frozen-sha256") + 1]), ("f.json", "c" * 64))
        self.assertEqual(two[2], "phase2")
        self.assertNotIn("--limit", two)

    def test_the_frozen_gate_runs_only_in_phase_2_and_only_checks(self):
        def commands(phase):
            seen = []
            space = {"PY": "py", "PHASE": phase, "ZIP": "z.zip", "RECORDS": "r", "SCRATCH": Path("s"),
                     "FROZEN": "f.json", "PHASE1_FROZEN_SHA256": "c" * 64, "REPO": ".",
                     "run": lambda *args, **kw: seen.append([str(a) for a in args])}
            exec(CODE["frozen-gate"], space)
            return seen

        self.assertEqual(commands(1), [])
        (two,) = commands(2)
        self.assertEqual((two[2], "--check-only" in two), ("phase2", True))
        order = [c["id"] for c in CELLS if c["cell_type"] == "code"]
        self.assertLess(order.index("frozen-gate"), order.index("inputs"))  # before any official data is touched

    def finish(self, phase, exit_code, make, killed=False, limit=0, records=False):
        with tempfile.TemporaryDirectory() as folder:
            working = Path(folder)
            (working / "v1_eval/test").mkdir(parents=True)
            (working / "v1_eval/run.lock").write_text("0")
            if records:
                (working / "v1_eval/test/000000.json").write_text("{}")
            for name in make:
                (working / name).write_text("{}")
            event = threading.Event()
            if killed:
                event.set()
            space = {"PHASE": phase, "REPO_SHA": SHA, "GPU": "T4", "EXIT": exit_code, "WORKING": working,
                     "RECORDS": working / "v1_eval", "KILLED": event, "LIMIT": limit, "STARTED": time.time(),
                     "json": json, "shutil": shutil, "time": time, "file_sha256": file_sha256}
            quiet(CODE["summary"], space)
            written = json.loads((working / f"run_summary_phase{phase}.json").read_text())
            return written, (working / "v1_eval").exists()

    def test_the_summary_tells_finished_from_paused_from_failed(self):
        one = ("phase1_frozen.json", "phase1_report.json", "phase1_records.zip")
        summary, loose = self.finish(1, 0, one)
        self.assertEqual(summary["status"], "finished")
        self.assertEqual(summary["phase1_frozen_sha256"], hashlib.sha256(b"{}").hexdigest())
        self.assertFalse(loose)  # the loose records were zipped
        self.assertEqual(self.finish(2, 0, ("phase2_report.json", "phase2_records.zip"))[0]["status"], "finished")
        self.assertEqual(self.finish(1, 0, one[:2])[0]["status"], "failed")
        self.assertEqual(self.finish(1, 1, one)[0]["status"], "failed")
        paused, loose = self.finish(2, -9, (), killed=True, records=True)
        self.assertEqual(paused["status"], "paused_for_time")
        self.assertTrue(loose)  # a pause keeps the records
        self.assertEqual(self.finish(2, -9, (), killed=True)[0]["status"], "failed")  # killed, with nothing saved
        self.assertEqual(self.finish(2, 0, (), limit=5)[0]["status"], "smoke")

    def test_the_hard_stop_kills_a_process_that_is_still_running(self):
        tree = ast.parse(CODE["checks"])
        tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run"]
        space = {"ENV": dict(os.environ), "subprocess": subprocess, "threading": threading, "time": time,
                 "HARD_STOP": time.time() + 3, "KILLED": threading.Event()}
        exec(compile(tree, "checks", "exec"), space)
        started = time.time()
        code = space["run"]("python", "-u", "-c", "import time; time.sleep(60)", check=False)
        self.assertNotEqual(code, 0)
        self.assertTrue(space["KILLED"].is_set())
        self.assertLess(time.time() - started, 30)


if __name__ == "__main__":
    unittest.main()
