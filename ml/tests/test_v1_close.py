"""The 5-D5 close script: the paired bootstrap and the float comparison, on made-up counts."""

from fractions import Fraction
import importlib.util
from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[2]
for path in (REPO / "ml", REPO / "ml/scripts", REPO / "ml/v1", REPO / "ml/v1_close"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

MISSING = next((m for m in ("numpy", "scipy", "torch") if importlib.util.find_spec(m) is None), None)
if MISSING is None:
    import final_analysis as fa


def families(tp, fp, fn):
    return {f"f{i}": {"tp": tp + i % 3, "fp": fp + i % 5, "fn": fn + i % 2} for i in range(99)}


@unittest.skipIf(MISSING, f"{MISSING} is not installed")
class CloseTests(unittest.TestCase):
    def test_identical_models_have_a_zero_interval(self):
        same = families(10, 30, 8)
        result = fa.bootstrap_difference(same, same)
        self.assertEqual(result["difference_interval"], [0.0, 0.0])
        self.assertEqual(result["share_of_replicates_v1_above_v0"], 0.0)

    def test_better_model_gets_a_positive_interval(self):
        result = fa.bootstrap_difference(families(12, 20, 8), families(10, 30, 8))
        self.assertGreater(result["difference_interval"][0], 0)

    def test_families_must_match(self):
        other = {f"g{i}": c for i, c in enumerate(families(1, 1, 1).values())}
        with self.assertRaises(ValueError):
            fa.bootstrap_difference(families(1, 1, 1), other)

    def test_draw_is_repeatable(self):
        a, b = families(12, 20, 8), families(10, 30, 8)
        self.assertEqual(fa.bootstrap_difference(a, b), fa.bootstrap_difference(a, b))

    def test_closeness_allows_last_digit_float_noise_only(self):
        self.assertLess(fa.closeness({"a": [1, 2.0, "x"]}, {"a": [1, 2.0 + 4e-16, "x"]}), 1e-15)
        for a, b in (({"a": 1}, {"a": 2}), ({"a": 1}, {"b": 1}), ({"a": [1]}, {"a": [1, 2]}), ({"a": 1}, {"a": 1.0})):
            with self.assertRaises(ValueError):
                fa.closeness(a, b)

    def test_incomplete_cause_splits_truncation_from_boundary_flags(self):
        def part(rows):
            return {"per_question": [{"question_id": q, "category_id": c, "search_complete": not issues, "processing_issues": issues,
                                      "candidate_counts": {"gold": 1}} for q, c, issues in rows]}
        v0 = part([("a", "cut", ["question_truncated_first64"]), ("b", "cut", ["question_truncated_first64", "boundary_review"]),
                   ("c", "other", ["boundary_review"]), ("d", "other", [])])
        v1 = part([("a", "cut", []), ("b", "cut", ["boundary_review"]), ("c", "other", []), ("d", "other", ["boundary_review"])])
        got = fa.incomplete_cause(v0, v1, {"cut"})
        self.assertEqual((got["v0_incomplete"], got["v1_incomplete"], got["v0_truncated"], got["v0_boundary"], got["v1_boundary"]),
                         (3, 2, 2, 2, 2))
        self.assertEqual((got["boundary_in_both"], got["v0_truncated_and_boundary"], got["v0_incomplete_without_truncation"]), (1, 1, 1))
        self.assertTrue(got["v1_incomplete_only_boundary"])

    def test_ship_threshold_is_v0s_exact_figure(self):
        self.assertEqual(fa.SHIP_F1, Fraction(2 * 1797, 2 * 1797 + 6377 + 846))


if __name__ == "__main__":
    unittest.main()
