"""Guards for the declared v1 experiment (ml/configs/cuad_v1_experiment.json).

The first class needs no model files, so it also runs on a fresh clone and in CI: a new or changed
catalogue question fails until someone counts its tokens and records them. The second class counts
again wherever a tokenizer is on disk.
"""

import hashlib
import importlib.util
from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "ml/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from check_cuad_families import canonical_sha256, read_json

CONFIG = read_json(REPO / "ml/configs/cuad_v1_experiment.json")
QUESTIONS = read_json(REPO / "ml/configs/category_questions.json")["questions"]
LIMIT = CONFIG["features"]["max_question_tokens"]


class DeclarationTests(unittest.TestCase):
    def test_every_catalogue_question_is_recorded_and_fits(self):
        recorded = {row["category_id"]: row for row in CONFIG["questions"]}
        self.assertEqual(sorted(recorded), sorted(q["category_id"] for q in QUESTIONS))
        for question in QUESTIONS:
            with self.subTest(question["category_id"]):
                row = recorded[question["category_id"]]
                digest = hashlib.sha256(question["question"].encode("utf-8")).hexdigest()
                self.assertEqual(row["question_sha256"], digest,
                                 "The question changed: count its tokens again and record them.")
                self.assertLessEqual(row["roberta_tokens"], LIMIT)
                self.assertLessEqual(row["deberta_tokens"], LIMIT)

    def test_the_files_the_declaration_points_at_are_unchanged(self):
        calibration = read_json(REPO / "ml/configs/cuad_calibration_v1.json")
        frozen = CONFIG["frozen_inputs"]
        for name, value in (
            ("split_freeze", read_json(REPO / "ml/configs/cuad_split_freeze.json")),
            ("family_manifest_v1", read_json(REPO / "ml/configs/cuad_family_manifest_v1.json")),
            ("category_questions", read_json(REPO / "ml/configs/category_questions.json")),
            ("training_source_v0", read_json(REPO / "ml/configs/cuad_training_source.json")),
        ):
            with self.subTest(name):
                self.assertEqual(frozen[name + "_canonical_sha256"], canonical_sha256(value))
        for block in ("method", "reliability"):
            with self.subTest(block):
                self.assertEqual(CONFIG["calibration"][block + "_canonical_sha256"],
                                 canonical_sha256(calibration[block]))


class TokenCountTests(unittest.TestCase):
    def check(self, arm, key, load):
        directory = REPO / CONFIG["arms"][arm]["asset_directory"]
        if not directory.is_dir():
            self.skipTest(f"missing {CONFIG['arms'][arm]['asset_directory']}/ (gitignored)")
        if importlib.util.find_spec("transformers") is None:
            self.skipTest("transformers is not installed")
        tokenizer = load(str(directory))
        recorded = {row["category_id"]: row[key] for row in CONFIG["questions"]}
        counted = {}
        for question in QUESTIONS:
            ids = tokenizer(question["question"], add_special_tokens=False)["input_ids"]
            counted[question["category_id"]] = len(ids)
        self.assertEqual(counted, recorded)
        self.assertEqual(tokenizer.num_special_tokens_to_add(pair=True),
                         CONFIG["arms"][arm]["special_tokens_in_pair"])

    def test_roberta_counts(self):
        def load(directory):
            from transformers import RobertaTokenizerFast
            return RobertaTokenizerFast.from_pretrained(directory, local_files_only=True,
                                                        add_prefix_space=False, trim_offsets=True)

        self.check("A", "roberta_tokens", load)

    def test_deberta_counts(self):
        if importlib.util.find_spec("sentencepiece") is None:
            self.skipTest("sentencepiece is not installed (ml/requirements-train.txt)")

        def load(directory):
            from transformers import DebertaV2TokenizerFast
            return DebertaV2TokenizerFast.from_pretrained(directory, local_files_only=True)

        self.check("B", "deberta_tokens", load)


if __name__ == "__main__":
    unittest.main()
