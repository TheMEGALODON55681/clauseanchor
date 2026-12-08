"""v1 keeps every question token, and refuses what the declaration says to refuse.

The first class needs only the tokenizers package. The others skip unless the
gitignored backbone files or torch are present.
"""

import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Lock
import unittest

REPO = Path(__file__).resolve().parents[2]
for path in (REPO / "ml", REPO / "ml/scripts", REPO / "ml/v1"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from check_cuad_families import canonical_sha256, read_json  # noqa: E402

CONFIG = read_json(REPO / "ml/configs/cuad_v1_experiment.json")
QUESTIONS = read_json(REPO / "ml/configs/category_questions.json")["questions"]


def missing(*modules):
    return next((m for m in modules if importlib.util.find_spec(m) is None), None)


def question_ids(window):
    return [i for i, s in zip(window.ids, window.sequence_ids) if s == 0]


class RecordingBackend:
    """Stands in for the model: keeps each window's question tokens, predicts nothing."""

    def __init__(self):
        self.seen = []

    def predict(self, windows):
        import numpy as np
        self.seen.extend(question_ids(w) for w in windows)
        logits = np.zeros((len(windows), 512), dtype=np.float32)
        return logits, logits.copy()


def analyzer_for(tokenizer, questions, catalogue_ids):
    from clauseanchor_core.analyzer_v1 import CandidateOnlyAnalyzerV1
    analyzer = object.__new__(CandidateOnlyAnalyzerV1)
    analyzer._tokenizer, analyzer._backend, analyzer._questions = tokenizer, RecordingBackend(), questions
    analyzer._manifest_sha256, analyzer.category_ids = "0" * 64, tuple(catalogue_ids)
    analyzer.batch_size, analyzer.max_windows_per_category, analyzer._lock = 1, None, Lock()
    return analyzer


def analyze(analyzer, text, categories):
    from clauseanchor_core import AnalysisContext, text_digest
    return analyzer.analyze(text, doc_id="t", text_sha256=text_digest(text), category_ids=categories,
                            context=AnalysisContext())


@unittest.skipIf(missing("tokenizers", "numpy"), "tokenizers and numpy are needed")
class LongQuestionTests(unittest.TestCase):
    """A word-per-token tokenizer, so this runs without any model file."""

    def tokenizer(self):
        from tokenizers import Regex, Tokenizer, models, normalizers, pre_tokenizers, processors
        from clauseanchor_core._inference_v1 import FeatureTokenizer
        vocabulary = {w: i for i, w in enumerate(["[PAD]", "[CLS]", "[SEP]", "[UNK]", "word"])}
        backend = Tokenizer(models.WordLevel(vocabulary, unk_token="[UNK]"))
        # Deletes what DeBERTa-v3's normalizer deletes or composes away, so offsets skip them.
        backend.normalizer = normalizers.Replace(Regex("[\u200B́]"), "")
        backend.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
        backend.post_processor = processors.TemplateProcessing(
            single="[CLS] $A [SEP]", pair="[CLS] $A [SEP] $B:1 [SEP]:1",
            special_tokens=[("[CLS]", 1), ("[SEP]", 2)])
        return FeatureTokenizer(backend, "B")

    def test_every_token_of_a_long_question_reaches_every_window(self):
        tokenizer, question, text = self.tokenizer(), "word " * 128, "word " * 1500
        raw, offsets = tokenizer.context(text)
        windows = [w for _, w, _ in tokenizer.windows(raw, offsets, question)]
        self.assertGreater(len(windows), 1)
        self.assertTrue(all(len(question_ids(w)) == 128 for w in windows))
        analyzer = analyzer_for(tokenizer, {"c": question}, ["c"])
        result = analyze(analyzer, text, ["c"])
        self.assertEqual([len(ids) for ids in analyzer._backend.seen], [128] * len(windows))
        self.assertNotIn("question_truncated_first64:c", result.warnings)

    def test_a_question_over_the_limit_is_refused_not_cut(self):
        with self.assertRaisesRegex(ValueError, "never cut"):
            self.tokenizer().question("word " * 129)

    def test_characters_the_normalizer_drops_are_kept_or_ignored(self):
        tokenizer = self.tokenizer()
        # An accent or zero-width mark right after a word joins that word's token.
        self.assertEqual(tokenizer.context("café a\u200B b")[1], [(0, 5), (6, 8), (9, 10)])
        # One that no token reaches is ignored, as the normalizer ignores it.
        self.assertEqual(tokenizer.context("a \u200B b")[1], [(0, 1), (4, 5)])
        raw, offsets = tokenizer.context("café word " * 600)
        self.assertGreater(sum(1 for _ in tokenizer.windows(raw, offsets, "word")), 1)

    def test_a_shard_that_does_not_hold_its_group_is_refused(self):
        import numpy as np
        import v1_features
        from prepare_cuad_features import file_spec

        def group(name):
            return {"group_id": name, "paragraphs": [{"index": 0, "context": "word " * 20, "questions": [
                {"question_id": name, "category_id": "c", "question": "word", "answers": [], "is_impossible": True}]}]}

        def change(root, name, write):
            # Keep every recorded hash right, so only the content gives it away.
            manifest = read_json(root / "manifest.json")
            write(root / name)
            manifest["files"][name] = file_spec(root / name)
            (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        other = json.dumps({"source_group": group("b"), "question_audit": []})
        wide = np.zeros((1, 512), dtype=np.int64)
        for name, write, message in (
                ("source.json", lambda p: p.write_text(other, encoding="utf-8"), "source group differs"),
                ("input_ids.npy", lambda p: np.save(p, wide), "shape or dtype")):
            with TemporaryDirectory() as temporary:
                root = Path(temporary)
                v1_features.build_shard(root, group("a"), self.tokenizer())
                v1_features.verify_shard(root, canonical_sha256(group("a")))
                change(root, name, write)
                with self.assertRaisesRegex(ValueError, message):
                    v1_features.verify_shard(root, canonical_sha256(group("a")))

    def test_offsets_move_past_leading_space(self):
        from clauseanchor_core._inference_v1 import repair_offsets
        self.assertEqual(repair_offsets("a  b\n", [(0, 1), (1, 4), (4, 5)]), [(0, 1), (3, 4), (5, 5)])
        # Pieces that share offsets stay in order when the last one takes an accent.
        self.assertEqual(repair_offsets("é", [(0, 1), (0, 1)]), [(0, 1), (0, 2)])


class CatalogueQuestionTests(unittest.TestCase):
    """The pinned tokenizers, through the v1 feature code and the v1 analyzer."""

    def pinned(self, arm):
        directory = REPO / CONFIG["arms"][arm]["asset_directory"]
        if not directory.is_dir():
            self.skipTest(f"missing {CONFIG['arms'][arm]['asset_directory']}/ (gitignored)")
        needed = ("tokenizers", "transformers", "numpy", "torch", *(("sentencepiece",) if arm == "B" else ()))
        if missing(*needed):
            self.skipTest(f"{missing(*needed)} is not installed (ml/requirements-train.txt)")
        from clauseanchor_core._inference_v1 import FeatureTokenizer
        import v1_assets
        backend = v1_assets.tokenizer_backend(REPO, arm)
        return backend, FeatureTokenizer(backend, arm)

    def check(self, arm):
        backend, tokenizer = self.pinned(arm)
        import numpy as np
        import v1_features
        full ={q["category_id"]: backend.encode(q["question"], add_special_tokens=False).ids for q in QUESTIONS}
        recorded = {row["category_id"]: row[("roberta" if arm == "A" else "deberta") + "_tokens"]
                    for row in CONFIG["questions"]}
        self.assertEqual({c: len(ids) for c, ids in full.items()}, recorded)
        context = "The supplier shall deliver the goods. " * 150
        group = {"group_id": "synthetic", "paragraphs": [{"index": 0, "context": context, "questions": [
            {"question_id": q["category_id"], "category_id": q["category_id"], "question": q["question"],
             "answers": [], "is_impossible": True} for q in QUESTIONS]}]}
        with TemporaryDirectory() as temporary:
            v1_features.build_shard(Path(temporary), group, tokenizer)
            ids = np.load(Path(temporary) / "input_ids.npy")
            sequences = np.load(Path(temporary) / "sequence_ids.npy")
            ranges = np.load(Path(temporary) / "question_ranges.npy")
        for question, (begin, end) in zip(QUESTIONS, ranges.tolist()):
            for row in range(begin, end):
                self.assertEqual(ids[row][sequences[row] == 0].tolist(), full[question["category_id"]])
        supported = [q for q in QUESTIONS if q["cuad_annotated"]]
        analyzer = analyzer_for(tokenizer, {q["category_id"]: q["question"] for q in supported},
                                [q["category_id"] for q in QUESTIONS])
        short = "The supplier shall deliver the goods."
        analyze(analyzer, short, [q["category_id"] for q in supported])
        self.assertEqual(analyzer._backend.seen, [full[q["category_id"]] for q in supported])

    def test_arm_a_keeps_every_catalogue_question(self):
        self.check("A")

    def test_arm_b_keeps_every_catalogue_question(self):
        self.check("B")

    def test_arm_b_offsets_hold_after_a_leading_control_character(self):
        tokenizer = self.pinned("B")[1]
        for lead in ("\x01 ", "\x1f ", "\x7f\n", " \x1f", "\x1f\x1f ", "\u200B "):
            text = lead + "aa bb"
            offsets = tokenizer.context(text)[1]
            self.assertEqual([text[a:b] for a, b in offsets], ["a", "a", "bb"], ascii(lead))
        # A no-break or ideographic space must not swallow the accent mark after it.
        for space in ("\xa0", "　"):
            text = "aa" + space + "́ bb"
            self.assertEqual(text[slice(*tokenizer.context(text)[1][-1])], "bb", ascii(space))


@unittest.skipIf(missing("torch", "transformers", "numpy"), "torch and transformers are needed")
class DebertaWeightRuleTests(unittest.TestCase):
    def load(self, change, **settings):
        import torch
        from transformers import DebertaV2Config, DebertaV2ForQuestionAnswering
        import v1_assets
        config = DebertaV2Config(vocab_size=32, hidden_size=8, num_hidden_layers=1, num_attention_heads=2,
                                 intermediate_size=8, relative_attention=True, position_buckets=4, num_labels=2,
                                 **settings)
        model =DebertaV2ForQuestionAnswering(config)
        stored = {k: v.clone() for k, v in model.state_dict().items() if k.startswith("deberta.")}
        stored["lm_predictions.lm_head.bias"] = stored["mask_predictions.dense.weight"] = torch.zeros(2)
        change(stored)
        with TemporaryDirectory() as temporary:
            torch.save(stored, Path(temporary) / "pytorch_model.bin")
            v1_assets.load_deberta_encoder(model, Path(temporary) / "pytorch_model.bin")

    def test_encoder_plus_pretraining_heads_loads(self):
        self.load(lambda stored: None)

    def test_a_position_table_the_model_has_no_slot_for_is_dropped(self):
        import torch
        self.load(lambda s: s.update({"deberta.embeddings.position_embeddings.weight": torch.zeros(2, 8)}),
                  position_biased_input=False)

    def test_unknown_or_missing_keys_refuse_the_file(self):
        import torch
        for change in (lambda s: s.update({"qa_outputs.weight": torch.zeros(2)}),
                       lambda s: s.update({"deberta.extra": torch.zeros(2)}),
                       lambda s: s.pop(next(iter(s)))):
            with self.assertRaisesRegex(ValueError, "declared rule"):
                self.load(change)


@unittest.skipIf(missing("torch", "numpy"), "torch is needed")
class DeclaredRunTests(unittest.TestCase):
    def test_only_the_declared_batch_and_the_whole_partitions_can_be_selected(self):
        from v1_train import is_declared
        frozen = {s + ".json": {"groups": [{"group_id": s}, {"group_id": s + "2"}]} for s in ("fit", "dev_select")}
        whole = {s: [canonical_sha256(g) for g in frozen[s + ".json"]["groups"]] for s in ("fit", "dev_select")}
        self.assertTrue(is_declared(16, {"groups": whole}, frozen))
        self.assertFalse(is_declared(2, {"groups": whole}, frozen))
        for split in whole:
            self.assertFalse(is_declared(16, {"groups": {**whole, split: whole[split][:1]}}, frozen), split)


class BundleTests(unittest.TestCase):
    def test_a_changed_or_extra_file_is_refused(self):
        from clauseanchor_core.artifacts import PACKAGES, file_spec, write_json
        from clauseanchor_core.artifacts_v1 import FILES, FORMAT, code_hashes, decoder_settings, verify_bundle
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in FILES:
                (root / name).write_bytes(b"x")
            for name in ("catalogue.json", "category_questions.json"):
                (root / name).write_bytes((REPO / "ml/configs" / name).read_bytes())
            write_json(root / "decoder.json", decoder_settings("A"))
            write_json(root / "provenance.json", {"arm": "A", "selected_checkpoint": "checkpoint-000001"})
            manifest = {"format": FORMAT, "contract_version": "2.0", "arm": "A", "checkpoint": "checkpoint-000001",
                        "files": {n: file_spec(root / n) for n in FILES}, "code_sha256_lf": code_hashes(),
                        "required_packages": PACKAGES}
            write_json(root / "manifest.json", manifest)
            digest = canonical_sha256(manifest)
            self.assertEqual(len(verify_bundle(root, digest)[2]), 41)
            (root / "extra").write_bytes(b"x")
            with self.assertRaisesRegex(ValueError, "Extra/missing/linked"):
                verify_bundle(root, digest)
            (root / "extra").unlink()
            (root / "model.safetensors").write_bytes(b"y")
            with self.assertRaisesRegex(ValueError, "hash/size mismatch"):
                verify_bundle(root, digest)


if __name__ == "__main__":
    unittest.main()
