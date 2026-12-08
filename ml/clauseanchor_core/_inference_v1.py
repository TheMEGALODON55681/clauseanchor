"""Tokenizers, windows and the QA model for both v1 arms.

Training features and inference both go through FeatureTokenizer, so windows and
offsets cannot drift apart. The decoder is v0's, imported unchanged.
"""

from copy import deepcopy
import math
from typing import NamedTuple

from ._inference import TorchBackend, disjoint_candidates, window_candidates  # noqa: F401 (re-exported)
from .artifacts import require
from .artifacts_v1 import ARMS, MAX_QUESTION_TOKENS

# Wide and no-break spaces. DeBERTa-v3's normalizer turns each into a plain space, but
# with an accent mark after one it swallows the mark too, which then sits in no token.
SPACES = dict.fromkeys((0xA0, *range(0x2000, 0x200B), 0x202F, 0x205F, 0x3000), " ")


def window_count(tokens, question_tokens, special_tokens):
    require(tokens > 0 and 0 < question_tokens <= MAX_QUESTION_TOKENS, "Empty context or invalid question budget.")
    capacity = 512 - question_tokens - special_tokens
    return 1 + max(0, math.ceil((tokens - capacity) / (capacity - 128)))


def repair_offsets(text, offsets):
    """Make DeBERTa-v3 offsets usable as source spans.

    They include the space before a word: move each start past it. The normalizer
    also composes accents into their letter and deletes control and zero-width
    characters, which leaves those outside every token: a token takes the ones
    right after it. Walk backwards so that pieces sharing offsets keep their order.
    """
    result, covered = [], bytearray(len(text))
    for start, end in offsets:
        covered[start:end] = b"\1" * (end - start)
        while start < end and text[start].isspace():
            start += 1
        result.append((start, end))
    for index in range(len(result) - 1, -1, -1):
        start, end = result[index]
        if start < end:
            while end < len(text) and not covered[end] and not text[end].isspace():
                covered[end] = 1
                end += 1
            result[index] = (start, end)
    return result


class Window(NamedTuple):
    ids: list
    attention_mask: list
    sequence_ids: list
    offsets: list


class FeatureTokenizer:
    """backend is a tokenizers.Tokenizer: the pinned files' or a bundle's tokenizer.json."""

    def __init__(self, backend, arm):
        from tokenizers import Tokenizer
        self.spec = ARMS[arm]
        self.backend = Tokenizer.from_str(backend.to_str())
        self.backend.no_padding()
        self.backend.no_truncation()
        # As v0: apply the postprocessor once, after truncation.
        self.raw = Tokenizer.from_str(self.backend.to_str())
        self.raw.post_processor = None
        self.questions = {}

    def question(self, text):
        if text not in self.questions:
            encoding = self.raw.encode(text, add_special_tokens=False)
            require(0 < len(encoding.ids) <= MAX_QUESTION_TOKENS,
                    "Question is empty or over the token limit; it is never cut.")
            self.questions[text] = encoding
        return self.questions[text]

    def context(self, text):
        repair = self.spec["repair_offsets"]
        source = text
        if repair:
            # A control character the normalizer deletes, in the blank run that opens
            # a text, shifts every later offset by one. Blank the run: same length.
            lead = 0
            while lead < len(text) and (text[lead].isspace() or self.erased(text[lead])):
                lead += 1
            source = (" " * lead + text[lead:]).translate(SPACES)
        raw =self.raw.encode(source, add_special_tokens=False)
        require(len(raw.ids) > 0, "Empty context.")
        offsets = self.backend.post_process(raw, add_special_tokens=False).offsets
        if repair:
            offsets = repair_offsets(text, offsets)
        covered = bytearray(len(text))
        for start, end in offsets:
            require(0 <= start <= end <= len(text), "Context offsets are not source code points.")
            covered[start:end] = b"\1" * (end - start)
        require(all(covered[i] or c.isspace() or (repair and self.erased(c)) for i, c in enumerate(text)),
                "Tokenizer lost source characters.")
        return raw, offsets

    def erased(self, character):
        """True for a character the tokenizer's own normalizer deletes."""
        return not self.backend.normalizer.normalize_str(character).strip()

    def window_count(self, raw_context, question):
        return window_count(len(raw_context.ids), len(self.question(question).ids), self.spec["special_tokens"])

    def windows(self, raw_context, full_offsets, question):
        query, source_ids = self.question(question), raw_context.ids
        capacity = 512 - len(query.ids) - self.spec["special_tokens"]
        context = deepcopy(raw_context)
        context.truncate(capacity, stride=128)
        rows = [context, *context.overflowing]
        require(len(rows) == self.window_count(raw_context, question), "Wrong overflow count.")
        repair = self.spec["repair_offsets"]
        for index, part in enumerate(rows):
            start = index * (capacity - 128)
            encoding = self.backend.post_process(query, part, add_special_tokens=True)
            encoding.pad(512, pad_id=self.spec["pad_id"], pad_token=self.spec["pad_token"])
            ids, sequences, offsets = encoding.ids, encoding.sequence_ids, list(encoding.offsets)
            positions = [i for i, s in enumerate(sequences) if s == 1]
            require(len(ids) == 512 and ids[0] == self.spec["cls_id"] and len(positions) == len(part.ids),
                    "Unexpected pair layout or null token.")
            require([ids[i] for i in positions] == source_ids[start:start + len(positions)],
                    "Overflow lost context token identity.")
            require([ids[i] for i, s in enumerate(sequences) if s == 0] == query.ids, "A question token was lost.")
            for i, span in zip(positions, full_offsets[start:start + len(positions)]):
                # A repaired span starts no earlier and ends no earlier than the tokenizer's.
                require(offsets[i] == span or (repair and offsets[i][0] <= span[0] and offsets[i][1] <= span[1]),
                        "Overflow lost source offsets.")
                offsets[i] = span
            yield start, Window(ids, encoding.attention_mask, sequences, offsets), positions


def qa_model(config_path, arm):
    """An unloaded two-output QA model of the arm's architecture."""
    if ARMS[arm]["model_type"] == "roberta":
        from transformers import RobertaConfig as Config, RobertaForQuestionAnswering as Model
    else:
        from transformers import DebertaV2Config as Config, DebertaV2ForQuestionAnswering as Model
    config = Config.from_json_file(str(config_path))
    require(config.model_type == ARMS[arm]["model_type"], "Config is for another architecture.")
    config.num_labels = 2
    config._attn_implementation = ARMS[arm]["attention"]
    return Model(config)


class TorchBackendV1(TorchBackend):
    """v0's predict(), with the arm's architecture."""

    def __init__(self, root, arm, device):
        import torch
        from safetensors.torch import load_file
        self.device = torch.device(device)
        require(device in ("cpu", "cuda"), "Use device=cpu or cuda.")
        require(device != "cuda" or torch.cuda.is_available(), "CUDA is unavailable; request CPU explicitly.")
        self.model = qa_model(root / "config.json", arm)
        state = load_file(str(root / "model.safetensors"), device="cpu")
        self.model.load_state_dict(state, strict=True)
        del state
        require(all(torch.isfinite(p).all().item() for p in self.model.parameters()), "Nonfinite model weights.")
        self.model.requires_grad_(False).to(self.device).eval()
