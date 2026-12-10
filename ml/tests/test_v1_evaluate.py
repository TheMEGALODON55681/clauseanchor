"""The v1 evaluation module: the frozen-record gate, resumable records, and the calibration eligibility rule.

The first classes use made-up tasks and a stand-in model. The last needs the rebuilt, gitignored frozen
partitions and the official test file, and skips without them.
"""

from datetime import datetime
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
for path in (REPO / "ml", REPO / "ml/scripts", REPO / "ml/v1"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

MISSING = next((m for m in ("numpy", "scipy") if importlib.util.find_spec(m) is None), None)
if MISSING is None:
    import v1_evaluate as ev
    from v1_common import CONFIG, canonical_sha256, read_json

FROZEN = REPO / "data/processed/cuad/frozen_v1/manifest.json"
TEST_FILE = REPO / "data/raw/cuad/official/test.json"


REPORT = {"calibration": {"extraction": {"questions": 4}}, "policy": {"measurement": {"per_question": [0] * 3}}}


def frozen_record(**changes):
    record = {"format": ev.FROZEN_FORMAT, "bundle_manifest_sha256": ev.MANIFEST_SHA256, "bundle_zip_sha256": ev.ZIP_SHA256,
              "selection_score_sha256": ev.SELECTION_SHA256, "experiment_sha256": canonical_sha256(CONFIG),
              "code_sha256_lf": ev.code_hashes(),
              "calibration": {"status": "unvalidated", "failed_checks": [], "completed_at_ist": "x",
                              "completed_by_deadline": True, "confidence": None, "runtime_activation": False},
              "policy": {"decision": "retain_candidate_only", "confidence": None, "accepted_findings": False,
                         "absence": False, "completed_at_ist": "x", "completed_by_deadline": True},
              "report_sha256": canonical_sha256(REPORT), "records": {"dev_cal": "a" * 64, "dev_policy": "b" * 64},
              "coverage": {"dev_cal_questions": 4, "dev_policy_questions": 3}}
    return {**record, **changes}


def task(i, context="a b c d e f g h", gold=((0, 1),)):
    body = {"question_id": f"q{i}", "gold": [{"start": a, "end": b} for a, b in gold]}
    return {**body, "context": context, "task_sha256": canonical_sha256(body)}


def check(result, task):
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise ValueError("bad result")


def pin(folder, report=REPORT, **changes):
    (Path(folder) / "phase1_report.json").write_text(json.dumps(report), encoding="utf-8")
    path = Path(folder) / "phase1_frozen.json"
    path.write_text(json.dumps(frozen_record(**changes)), encoding="utf-8")
    return path, ev.file_sha256(path)


@unittest.skipIf(MISSING, f"{MISSING} is not installed")
@unittest.skipIf(MISSING, f"{MISSING} is not installed")
class FrozenGateTests(unittest.TestCase):
    def pinned(self, folder, report=REPORT, **changes):
        return pin(folder, report, **changes)

    def test_the_pinned_record_for_this_bundle_and_code_passes(self):
        with TemporaryDirectory() as folder:
            path, digest = self.pinned(folder)
            self.assertEqual(ev.check_frozen(path, digest)["bundle_manifest_sha256"], ev.MANIFEST_SHA256)
            ev.check_frozen(str(path), digest)  # the command line passes a string

    def test_a_missing_or_wrong_pin_stops_before_the_test(self):
        with TemporaryDirectory() as folder:
            path, digest = self.pinned(folder)
            for bad in ("", digest.upper(), digest[:-1], "0" * 64, None):
                with self.subTest(bad), self.assertRaises(ValueError):
                    ev.check_frozen(path, bad)

    def test_a_record_for_another_bundle_declaration_or_code_stops(self):
        with TemporaryDirectory() as folder:
            for change in ({"bundle_manifest_sha256": "1" * 64}, {"bundle_zip_sha256": "2" * 64},
                           {"experiment_sha256": "3" * 64}, {"format": "other"}, {"selection_score_sha256": "5" * 64},
                           {"code_sha256_lf": {**ev.code_hashes(), "ml/v1/v1_evaluate.py": "4" * 64}}):
                with self.subTest(list(change)):
                    path, digest = self.pinned(folder, **change)
                    with self.assertRaises(ValueError):
                        ev.check_frozen(path, digest)

    def test_a_record_that_is_not_a_finished_phase_1_record_stops(self):
        calibration = frozen_record()["calibration"]
        policy = frozen_record()["policy"]
        with TemporaryDirectory() as folder:
            for change in ({"calibration": {**calibration, "confidence": 0.9}},
                           {"calibration": {**calibration, "runtime_activation": True}},
                           {"policy": {**policy, "accepted_findings": True}}, {"policy": {**policy, "absence": True}},
                           {"policy": {**policy, "decision": "accept"}}, {"records": {"dev_cal": "a" * 64}},
                           {"records": {"dev_cal": "A" * 64, "dev_policy": "b" * 64}},
                           {"coverage": {"dev_cal_questions": 0, "dev_policy_questions": 3}}, {"extra": 1}):
                with self.subTest(list(change)):
                    path, digest = self.pinned(folder, **change)
                    with self.assertRaises((ValueError, KeyError)):
                        ev.check_frozen(path, digest)

    def test_the_report_beside_the_record_must_be_the_one_it_froze(self):
        with TemporaryDirectory() as folder:
            path, digest = self.pinned(folder, report={**REPORT, "policy": {"measurement": {"per_question": [0] * 4}}})
            with self.assertRaisesRegex(ValueError, "report beside"):
                ev.check_frozen(path, digest)

    def test_the_code_hash_covers_this_module(self):
        self.assertIn("ml/v1/v1_evaluate.py", ev.code_hashes())
        self.assertIn("ml/clauseanchor_core/analyzer_v1.py", ev.code_hashes())

    def test_phase_2_after_the_deadline_never_builds_the_test_tasks_even_to_resume(self):
        late = ev.deadline("official_test").replace(year=2027)
        for records in (False, True):
            with self.subTest(records=records), TemporaryDirectory() as folder:
                path, digest = self.pinned(folder)
                if records:
                    (Path(folder) / "work/test").mkdir(parents=True)
                    (Path(folder) / "work/test/000000.json").write_text("{}")
                with mock.patch.object(ev, "now_ist", return_value=late), \
                        mock.patch.object(ev, "test_tasks", side_effect=AssertionError("test tasks were built")):
                    with self.assertRaisesRegex(ValueError, "deadline has passed"):
                        ev.phase2(Path(folder), {}, Path(folder) / "work", "cpu", path, digest)

    def test_an_unfinished_test_run_returns_without_a_report(self):
        with TemporaryDirectory() as folder:
            path, digest = self.pinned(folder)
            with mock.patch.object(ev, "test_tasks", return_value=([], {})), \
                    mock.patch.object(ev, "make_analyzer", return_value=object()), \
                    mock.patch.object(ev, "collect", return_value=(False, [])) as collect:
                self.assertIsNone(ev.phase2(Path(folder), {}, Path(folder) / "work", "cpu", path, digest, limit=1))
            self.assertEqual(collect.call_args.args[0], Path(folder) / "work/test")
            self.assertFalse((Path(folder) / "phase2_report.json").exists())

    def test_check_only_stops_after_the_gate_without_reading_the_test(self):
        with TemporaryDirectory() as folder:
            path, digest = self.pinned(folder)
            with mock.patch.object(ev, "test_tasks", side_effect=AssertionError("test tasks were built")):
                self.assertIsNone(ev.phase2(Path(folder), {}, Path(folder) / "work", "cpu", path, digest, check_only=True))
            with self.assertRaises(ValueError):
                ev.phase2(Path(folder), {}, Path(folder) / "work", "cpu", path, "0" * 64, check_only=True)


MICRO = {"predicted": 1, "tp": 1, "fp": 0, "fn": 0}


@unittest.skipIf(MISSING, f"{MISSING} is not installed")
class CompletedPhaseTests(unittest.TestCase):
    """A phase that reaches its end writes its files to --output, and to --work when no --output is given.

    The model, the data and the measurements are stand-ins. What runs for real is the code that binds the
    folders, writes the reports and the frozen record, and the phase 2 gate that reads what phase 1 wrote.
    """

    def setUp(self):
        self.early = mock.patch.object(ev, "now_ist", return_value=datetime(2026, 12, 10, tzinfo=ev.IST))
        self.early.start()
        self.addCleanup(self.early.stop)

    def run_phase1(self, work, output=None):
        cal = [{**task(i), "family_id": f"cal{i}", "category_id": "c"} for i in range(3)]
        pol = [{**task(i), "family_id": f"pol{i}", "category_id": "c"} for i in range(3)]
        calibration = {"assessment": {"status": "unvalidated", "failed_checks": []}, "extraction": {"questions": 3}}
        with mock.patch.object(ev, "dev_tasks", side_effect=[cal, pol]), \
                mock.patch.object(ev, "make_analyzer", return_value=object()), \
                mock.patch.object(ev, "parity"), \
                mock.patch.object(ev, "collect", side_effect=[(True, []), (True, [])]), \
                mock.patch.object(ev, "calibrate", return_value=calibration), \
                mock.patch.object(ev, "measure", return_value={"candidate_metrics": {"micro": MICRO}, "per_question": [0] * 3}), \
                mock.patch.object(ev, "record_digest", return_value="d" * 64):
            return ev.phase1(Path("bundle"), {}, work, "cpu", output=output)

    def test_phase_1_writes_its_three_files_and_phase_2_accepts_them(self):
        with TemporaryDirectory() as folder:
            work = Path(folder) / "work"
            self.assertIsNotNone(self.run_phase1(work))
            names = {"phase1_report.json", "phase1_frozen.json", "phase1_records.zip"}
            self.assertEqual({p.name for p in work.iterdir()}, names)
            frozen = work / "phase1_frozen.json"
            ev.check_frozen(str(frozen), ev.file_sha256(frozen))

    def test_phase_1_with_an_output_folder_writes_there_and_not_beside_the_records(self):
        with TemporaryDirectory() as folder:
            work, output = Path(folder) / "work", Path(folder) / "out"
            self.assertIsNotNone(self.run_phase1(work, output))
            self.assertEqual({p.name for p in output.iterdir()},
                             {"phase1_report.json", "phase1_frozen.json", "phase1_records.zip"})
            self.assertFalse(list(work.glob("phase1_*")))

    def run_phase2(self, folder, output=None):
        path, digest = pin(folder)
        scores = {"full_official_test": {"frozen_candidate_pipeline_anchored": {"candidate_metrics": {"micro": MICRO}}}}
        with mock.patch.object(ev, "test_tasks", return_value=([task(0)], {"documents": 1})), \
                mock.patch.object(ev, "make_analyzer", return_value=object()), \
                mock.patch.object(ev, "collect", return_value=(True, [{}])), \
                mock.patch.object(ev, "score_test", return_value=scores), \
                mock.patch.object(ev, "record_digest", return_value="d" * 64):
            return ev.phase2(Path(folder), {}, Path(folder) / "work", "cpu", str(path), digest, output=output)

    def test_phase_2_writes_its_report_and_records_beside_the_work_folder_by_default(self):
        with TemporaryDirectory() as folder:
            report = self.run_phase2(folder)
            self.assertEqual(report["status"], "official_test_complete")
            self.assertEqual({p.name for p in (Path(folder) / "work").glob("phase2_*")},
                             {"phase2_report.json", "phase2_records.zip"})

    def test_phase_2_with_an_output_folder_writes_there(self):
        with TemporaryDirectory() as folder:
            output = Path(folder) / "out"
            self.assertIsNotNone(self.run_phase2(folder, output))
            self.assertEqual({p.name for p in output.iterdir()}, {"phase2_report.json", "phase2_records.zip"})
            self.assertFalse(list((Path(folder) / "work").glob("phase2_*")))


@unittest.skipIf(MISSING, f"{MISSING} is not installed")
class RecordTests(unittest.TestCase):
    def setUp(self):
        self.tasks = [task(i) for i in range(5)]
        self.calls = []

    def produce(self, t):
        self.calls.append(t["question_id"])
        return {"ok": True}

    def test_a_limited_run_resumes_and_the_second_pass_makes_only_the_rest(self):
        with TemporaryDirectory() as folder:
            done, _ = ev.collect(folder, self.tasks, "run", self.produce, check, limit=2)
            self.assertFalse(done)
            done, results = ev.collect(folder, self.tasks, "run", self.produce, check)
            self.assertTrue(done)
            self.assertEqual((self.calls, len(results)), (["q0", "q1", "q2", "q3", "q4"], 5))

    def test_a_changed_record_or_run_stops_before_any_new_call(self):
        with TemporaryDirectory() as folder:
            ev.collect(folder, self.tasks, "run", self.produce, check, limit=2)
            self.calls.clear()
            with self.assertRaises(ValueError):  # another run identity
                ev.collect(folder, self.tasks, "other", self.produce, check)
            path = Path(folder) / "000001.json"
            record = json.loads(path.read_text())
            record["payload"]["result"]["extra"] = 1
            path.write_text(json.dumps(record))
            with self.assertRaises(ValueError):  # a payload that no longer matches its checksum
                ev.collect(folder, self.tasks, "run", self.produce, check)
            (Path(folder) / "000009.json").write_text("{}")
            with self.assertRaises(ValueError):  # a record for no task
                ev.collect(folder, self.tasks, "run", self.produce, check)
            self.assertEqual(self.calls, [])

    def test_a_result_the_check_refuses_is_never_saved(self):
        with TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                ev.collect(folder, self.tasks, "run", lambda t: {"ok": False}, check)
            self.assertEqual(list(Path(folder).glob("*.json")), [])

    def test_raw_candidates_must_be_positive_disjoint_and_inside_the_text(self):
        t = task(0, context="x" * 50)
        good = {"windows": 3, "selected": [{"start": 0, "end": 5, "margin": 1.5, "boundary_review": False},
                                           {"start": 5, "end": 9, "margin": 0.5, "boundary_review": True}]}
        ev.check_raw(good, t)
        for bad in ({**good, "windows": 0},
                    {**good, "selected": [{**good["selected"][0], "margin": 0.0}]},
                    {**good, "selected": [{**good["selected"][0], "end": 51}]},
                    {**good, "selected": [good["selected"][0], {**good["selected"][1], "start": 4}]},
                    {**good, "selected": [{**good["selected"][0], "boundary_review": 1}]}):
            with self.subTest(bad), self.assertRaises(ValueError):
                ev.check_raw(bad, t)


@unittest.skipIf(MISSING, f"{MISSING} is not installed")
class CalibrationTests(unittest.TestCase):
    def test_a_question_with_a_boundary_review_candidate_gives_no_calibration_rows_but_stays_in_the_counts(self):
        tasks = [task(0, gold=((0, 10),)), task(1, gold=((0, 10),)), task(2, gold=())]
        tasks[0].update(group_id="g0", family_id="f0", category_id="c")
        tasks[1].update(group_id="g1", family_id="f1", category_id="c")
        tasks[2].update(group_id="g2", family_id="f2", category_id="c")
        results = [{"windows": 1, "selected": [{"start": 0, "end": 10, "margin": 4.0, "boundary_review": True}]},
                   {"windows": 1, "selected": [{"start": 0, "end": 10, "margin": 3.0, "boundary_review": False},
                                               {"start": 20, "end": 30, "margin": 1.0, "boundary_review": False}]},
                   {"windows": 1, "selected": []}]
        out = ev.calibrate(tasks, results, in_time=True)
        extraction = out["extraction"]
        self.assertEqual((extraction["eligible_candidates"], extraction["excluded_candidates_boundary_review"],
                          extraction["excluded_questions"], extraction["zero_candidate_questions"]), (2, 1, 1, 1))
        micro = extraction["all_selected_anchored"]["micro"]
        self.assertEqual((micro["tp"], micro["fp"], micro["fn"]), (2, 1, 0))
        # Far too few candidates for v0's gate: the method is unchanged, so the answer is "unvalidated".
        self.assertEqual(out["assessment"]["status"], "unvalidated")
        self.assertIn("all_folds_fitted", out["assessment"]["failed_checks"])

    def test_the_declared_method_and_gate_are_v0s(self):
        config = read_json(REPO / ev.CALIBRATION)
        self.assertEqual(canonical_sha256(config["method"]), CONFIG["calibration"]["method_canonical_sha256"])
        self.assertEqual(canonical_sha256(config["reliability"]), CONFIG["calibration"]["reliability_canonical_sha256"])


@unittest.skipIf(MISSING or not FROZEN.exists(), "needs the rebuilt frozen partitions")
class FrozenInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prompts = {q["category_id"]: q["question"] for q in read_json(REPO / "ml/configs/category_questions.json")["questions"]
                   if q["cuad_annotated"]}
        cls.prompts = prompts
        cls.cal, cls.pol = ev.dev_tasks("dev_cal", prompts), ev.dev_tasks("dev_policy", prompts)

    def test_the_partitions_are_the_frozen_ones_and_do_not_share_a_family(self):
        manifest = read_json(FROZEN)["partitions"]
        for name, tasks in (("dev_cal", self.cal), ("dev_policy", self.pol)):
            summary = manifest[name]["summary"]
            self.assertEqual((len(tasks), len({t["group_id"] for t in tasks}), len({t["family_id"] for t in tasks})),
                             (summary["questions"], summary["exact_text_groups"], summary["family_units"]))
            self.assertEqual(sum(len(t["gold"]) for t in tasks), summary["answer_spans"])
        self.assertFalse({t["family_id"] for t in self.cal} & {t["family_id"] for t in self.pol})

    @unittest.skipIf(not TEST_FILE.exists(), "needs the official test file")
    def test_the_test_tasks_are_the_frozen_102_documents_and_93_sensitivity_documents(self):
        tasks, coverage = ev.test_tasks(self.prompts)
        final = read_json(REPO / ev.FINAL)
        self.assertEqual((len(tasks), coverage["documents"], coverage["families"]),
                         (final["official_test_questions"], final["official_test_documents"], 99))
        self.assertEqual(len({t["group_id"] for t in tasks if t["in_sensitivity"]}), final["sensitivity_documents"])
        self.assertEqual(sum(len(t["gold"]) for t in tasks), final["official_test_answer_records"])
        self.assertFalse({t["group_id"] for t in tasks} & {t["group_id"] for t in self.cal + self.pol})
        self.assertTrue(all("windows_total" not in t and "original_question_tokens" not in t for t in tasks))


if __name__ == "__main__":
    unittest.main()
