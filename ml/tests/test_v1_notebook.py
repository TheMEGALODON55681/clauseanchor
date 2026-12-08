"""The Kaggle notebook for arm A: it parses, and its session guards stop where they should.

Standard library only. The training function is a stand-in, so no model files are needed.
"""

import ast
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest

REPO = Path(__file__).resolve().parents[2]
CELLS = json.loads((REPO / "ml/notebooks/train_v1_kaggle.ipynb").read_text(encoding="utf-8"))["cells"]
CODE = {cell["id"]: "".join(cell["source"]) for cell in CELLS if cell["cell_type"] == "code"}
SETTINGS = {"smoke_updates": 0, "max_projected_hours": 10}


def driver():
    holder, namespace = {}, {"__name__": "driver"}
    exec(CODE["driver"], holder)
    exec(compile(holder["DRIVER"], "driver.py", "exec"), namespace)
    return namespace


def notebook_run(hard_stop):
    """The notebook's own process runner, taken out of its cell, with a deadline of the test's choosing."""
    tree = ast.parse(CODE["checks"])
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "run"]
    namespace = {"ENV": dict(os.environ), "subprocess": subprocess, "threading": threading, "time": time,
                 "HARD_STOP": hard_stop, "KILLED": threading.Event()}
    exec(compile(tree, "checks", "exec"), namespace)
    return namespace


def summary_status(killed, checkpoint):
    """The last cell's verdict when the training process left no summary of its own."""
    with tempfile.TemporaryDirectory() as folder:
        working = Path(folder)
        run_dir = working / "training_v1_arm_a"
        run_dir.mkdir()
        if checkpoint:
            (run_dir / "latest.json").write_text("{}")
        event = threading.Event()
        if killed:
            event.set()
        namespace = {"WORKING": working, "RUN": run_dir, "KILLED": event, "EXIT": -9, "json": json}
        with redirect_stdout(io.StringIO()):
            exec(CODE["summary"], namespace)
        return namespace["status"]


class Session:
    """A stand-in for the clock and for v1_train: every update takes the same time."""

    def __init__(self, seconds, total=3474, done=0):
        self.seconds, self.total, self.done = seconds, total, done
        self.clock, self.limits = 0.0, []

    def step(self, limit):
        self.limits.append(limit)
        count = min(self.total - self.done, self.total if limit is None else limit)
        self.done += count
        self.clock += count * self.seconds
        progress = {"global_step": self.done, "completed": self.done == self.total, "epoch": 0}
        return progress, [{"seconds": self.seconds}] * count, self.total

    def train(self, dev_windows=1000, **settings):
        with redirect_stdout(io.StringIO()):
            return driver()["train"](self.step, {**SETTINGS, **settings}, dev_windows, lambda: self.clock)


class NotebookTests(unittest.TestCase):
    def test_cells_compile_and_hold_no_output(self):
        for name, source in CODE.items():
            compile(source, name, "exec")
        for cell in CELLS:
            if cell["cell_type"] == "code":
                self.assertEqual((cell["outputs"], cell["execution_count"]), ([], None))

    def test_the_pins_are_filled_in(self):
        self.assertRegex(CODE["pin"], re.compile(r'^REPO_SHA = "[0-9a-f]{40}"$', re.MULTILINE))
        self.assertRegex(CODE["features"], r'LAPTOP_FEATURES_SHA256 = "[0-9a-f]{64}"')
        self.assertRegex(CODE["pin"], re.compile(r"^CONTINUE_RUN = False$", re.MULTILINE))

    def test_a_fast_run_finishes_after_the_200_update_measurement(self):
        session = Session(0.5)
        status, progress, total, seconds, projected = session.train()
        self.assertEqual((status, progress["global_step"], total, seconds), ("trained", 3474, 3474, 0.5))
        self.assertEqual(session.limits, [200, None])
        self.assertLess(projected, 1)

    def test_a_slow_run_stops_after_200_updates(self):
        session = Session(20)
        status, progress, _, _, projected = session.train()
        self.assertEqual((status, progress["global_step"], session.limits), ("stopped_projection", 200, [200]))
        self.assertGreater(projected, 10)

    def test_a_finished_run_goes_straight_to_scoring(self):
        status, _, _, seconds, projected = Session(1, done=3474).train()
        self.assertEqual((status, seconds, projected), ("trained", None, None))

    def test_a_short_local_run_trains_in_two_pieces(self):
        session = Session(1)
        status, progress, _, _, _ = session.train(smoke_updates=10)
        self.assertEqual((session.limits, status, progress["global_step"]), ([5, 5], "trained", 10))

    def test_the_hard_stop_kills_a_process_that_is_still_running(self):
        started = time.time()
        space = notebook_run(started + 5)
        with redirect_stdout(io.StringIO()) as printed:
            code = space["run"](sys.executable, "-u", "-c", "print('on'); import time; time.sleep(60)",
                                check=False)
        self.assertNotEqual(code, 0)
        self.assertTrue(space["KILLED"].is_set())
        self.assertEqual(printed.getvalue(), "on\n")
        self.assertLess(time.time() - started, 30)

    def test_a_process_that_dies_by_itself_is_not_the_hard_stop(self):
        space = notebook_run(time.time() + 60)
        with redirect_stdout(io.StringIO()):
            code = space["run"](sys.executable, "-c", "raise SystemExit(3)", check=False)
        self.assertEqual((code, space["KILLED"].is_set()), (3, False))

    def test_only_a_timer_kill_with_a_checkpoint_is_a_pause(self):
        self.assertEqual(summary_status(killed=True, checkpoint=True), "paused_for_time")
        self.assertEqual(summary_status(killed=False, checkpoint=True), "failed")
        self.assertEqual(summary_status(killed=True, checkpoint=False), "failed")


if __name__ == "__main__":
    unittest.main()
