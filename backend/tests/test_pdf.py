from __future__ import annotations

import base64
import binascii
import hashlib
import importlib.util
import io
import logging
import random
import struct
import time
import zipfile
import zlib
from collections.abc import Callable
from itertools import accumulate

import pdfminer
import pdfplumber
import pytest
from pdfminer import pdfdocument, pdffont, pdfinterp, pdftypes
from pdfminer.converter import PDFLayoutAnalyzer, PDFPageAggregator
from pdfminer.lzw import lzwdecode
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser
from pdfminer.pdftypes import PDFObjRef, PDFStream, resolve1
from pdfminer.psparser import LIT
from pdfminer.runlength import rldecode
from pdfplumber import page as plumber_page
from pdfplumber.page import Page, PDFPageAggregatorWithMarkedContent

from app.parsing import pdf as pdf_module
from app.parsing.assemble import TextAssembler
from app.parsing.detect import detect_type
from app.parsing.errors import (
    MAX_DECODED_BYTES,
    MAX_DRAWS,
    MAX_PAGE_GLYPHS,
    MAX_PAGE_OPERATORS,
    MAX_PDF_PAGES,
    MAX_PRICED_NANOSECONDS,
    ErrorCode,
    ParseError,
    WarningCode,
)
from app.parsing.model import ParsedDocument, ParseWarning
from app.parsing.pdf import parse_pdf
from tests.fixtures.build import PAGE_HEIGHT, PAGE_WIDTH, _raw_pdf, ascii85_pdf, unmapped_pdf

SWEEP_MUTANTS = 300
CHUNK = pdf_module._FLATE_CHUNK


def texts(doc: ParsedDocument) -> list[str]:
    return [block.text for block in doc.blocks]


def make_zip(*names: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, b"<x/>")
    return buffer.getvalue()


# detect_type


def test_detect_type_names_a_pdf_and_a_docx(fixture_bytes: dict[str, bytes]) -> None:
    assert detect_type(fixture_bytes["simple.pdf"]) == "pdf"
    assert detect_type(make_zip("[Content_Types].xml", "word/document.xml")) == "docx"


@pytest.mark.parametrize(
    "prefix",
    [b"\n", b"\xef\xbb\xbf", bytes(100), bytes(1019)],
    ids=["newline", "bom", "100_bytes", "1019_bytes"],
)
def test_detect_type_finds_the_pdf_header_in_the_first_1024_bytes(
    prefix: bytes, fixture_bytes: dict[str, bytes]
) -> None:
    assert detect_type(prefix + fixture_bytes["simple.pdf"]) == "pdf"


def test_a_package_that_mentions_a_pdf_header_is_still_a_docx() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:  # stored, so the text sits in the first bytes
        archive.writestr("[Content_Types].xml", b"%PDF-1.4")
        archive.writestr("word/document.xml", b"<x/>")
    assert detect_type(buffer.getvalue()) == "docx"


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"", ErrorCode.EMPTY_FILE),
        (b"plain text", ErrorCode.UNSUPPORTED_TYPE),
        (
            b"\xd0\xcf\x11\xe0" + bytes(64),
            ErrorCode.UNSUPPORTED_TYPE,
        ),  # legacy .doc, encrypted OOXML
        (make_zip("xl/workbook.xml"), ErrorCode.UNSUPPORTED_TYPE),
        (make_zip("word/document.xml", "word/vbaProject.bin"), ErrorCode.UNSUPPORTED_TYPE),
        (b"PK\x03\x04" + b"junk" * 16, ErrorCode.MALFORMED_FILE),
        (bytes(1020) + b"%PDF-1.4", ErrorCode.UNSUPPORTED_TYPE),  # the header ends past byte 1024
    ],
    ids=["empty", "text", "legacy_doc", "xlsx", "docm", "bad_zip", "header_too_late"],
)
def test_detect_type_rejects_with_a_fixed_code(data: bytes, code: ErrorCode) -> None:
    with pytest.raises(ParseError) as exc:
        detect_type(data)
    assert exc.value.code == code
    assert exc.value.__context__ is None or exc.value.__suppress_context__


# parse_pdf: text, order and offsets


def test_simple_pdf_gives_numbered_clauses_as_blocks_with_page_separators(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["simple.pdf"])
    assert texts(doc) == [
        "SERVICES AGREEMENT",
        "1. Definitions",
        "1.1 In this Agreement the following\nwords have these meanings.",
        '(a) "Services" means the work',
        "(i) described in Schedule 1.",
        "2. Term",
        "2.1 This Agreement starts on the Effective Date.",
    ]
    assert doc.source_text == (
        "SERVICES AGREEMENT\n1. Definitions\n1.1 In this Agreement the following\n"
        'words have these meanings.\n(a) "Services" means the work\n(i) described in '
        "Schedule 1.\n\n2. Term\n2.1 This Agreement starts on the Effective Date."
    )
    assert [b.page for b in doc.blocks] == [1, 1, 1, 1, 1, 2, 2]
    assert [dict(b.locator) for b in doc.blocks] == [
        {"page": 1, "block": 1},
        {"page": 1, "block": 2},
        {"page": 1, "block": 3},
        {"page": 1, "block": 4},
        {"page": 1, "block": 5},
        {"page": 2, "block": 1},
        {"page": 2, "block": 2},
    ]
    assert {b.kind for b in doc.blocks} == {"text"}
    assert doc.media_type == "application/pdf"
    assert doc.page_count == 2
    assert doc.warnings == ()
    assert doc.decorations == ()
    assert (doc.coverage.pages_total, doc.coverage.pages_with_text) == (2, 2)
    assert (doc.coverage.chars, doc.coverage.partial) == (len(doc.source_text), False)
    assert doc.text_sha256 == hashlib.sha256(doc.source_text.encode("utf-8")).hexdigest()


def test_block_bboxes_sit_inside_the_page_and_wrap_the_text(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["simple.pdf"])
    for block in doc.blocks:
        assert block.bbox is not None
        x0, top, x1, bottom = block.bbox
        assert 0 <= x0 < x1 <= PAGE_WIDTH
        assert 0 <= top < bottom <= PAGE_HEIGHT
    title = doc.blocks[0].bbox
    assert title is not None
    assert title[0] == pytest.approx(72.0, abs=0.5)
    assert title[1] == pytest.approx(90 - 14, abs=4)


def test_two_columns_read_left_column_then_right_after_a_full_width_title(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["two_column.pdf"])
    assert texts(doc) == [
        "TWO COLUMN AGREEMENT",
        "Left one alpha beta gamma\nLeft two delta epsilon\nLeft three zeta eta\n"
        "Left four theta iota",
        "Right one kappa lambda mu\nRight two nu xi omicron\nRight three pi rho sigma\n"
        "Right four tau upsilon phi",
    ]
    assert doc.warnings == ()


def test_a_wrapped_paragraph_stays_one_block_and_spacing_starts_the_next(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["long_lines.pdf"])
    assert len(doc.blocks) == 2
    assert doc.blocks[0].text.count("\n") == 4
    assert doc.blocks[0].text.startswith("The Supplier shall provide")
    assert doc.blocks[1].text.startswith("The Customer shall pay")


def test_a_word_hyphenated_across_a_line_break_is_left_as_it_is(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["long_lines.pdf"])
    assert "the parties agree-\nment becomes effective" in doc.source_text


def test_ligatures_survive_and_space_runs_and_nbsp_become_single_spaces(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["latin_unicode.pdf"])
    assert doc.source_text == (
        "\u201cSmart\u201d quotes and caf\u00e9 na\u00efve\n"
        "Non breaking double spaces\n"
        "\ufb01nal terms"
    )
    assert "\ufb01" in doc.source_text


def test_hanging_indents_keep_a_clause_together_and_a_return_to_the_edge_starts_a_block(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["tight_clauses.pdf"])
    assert texts(doc) == [
        "1.1 The Supplier shall perform the Services\nwith reasonable skill and care.",
        "1.2 The Customer shall pay the Charges\nwithin thirty days of invoice.",
        '"Force Majeure" means an event beyond\nthe reasonable control of a party.',
        '"Party" means a party to this Agreement.',
    ]


def test_a_blank_page_adds_no_block_and_keeps_the_page_numbers(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["blank_page.pdf"])
    assert doc.source_text == "1. First page\n\n3. Third page"
    assert [b.page for b in doc.blocks] == [1, 3]
    assert (doc.coverage.pages_total, doc.coverage.pages_with_text) == (3, 2)
    assert doc.warnings == (ParseWarning(WarningCode.BLANK_PAGE, page=2),)
    assert doc.coverage.partial is False


def test_a_page_that_opens_on_an_indented_tail_still_splits_later_hanging_paragraphs(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["hanging_page_break.pdf"])
    assert [(b.page, b.text) for b in doc.blocks] == [
        (
            1,
            '"Term" means the period that starts on the Effective Date\n'
            "and runs until this Agreement ends",
        ),
        (2, "or is terminated under clause 9 or clause 10."),
        (2, '"Fee" means the amount payable\nunder Schedule 2.'),
        (2, '"Day" means a calendar day.'),
    ]


def test_a_first_line_indent_does_not_cut_a_paragraph_after_its_first_line(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["first_line_indent.pdf"])
    assert [b.text.count("\n") for b in doc.blocks] == [0, 2, 2, 2]
    assert doc.blocks[2].text.startswith("The Customer shall pay")


def test_page_numbers_far_right_stay_on_their_row_and_raise_no_warning(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["contents.pdf"])
    assert doc.source_text == ("CONTENTS\n1. Definitions 3\n2. Term 5\n3. Fees 7\n4. Termination 9")
    assert doc.warnings == ()


def test_a_word_with_no_text_is_dropped_before_layout(
    fixture_bytes: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A font whose ToUnicode map is damaged can give a word with no characters. Layout divides
    # by word length, and an empty line would reach the assembler as an empty block.
    clean = parse_pdf(fixture_bytes["simple.pdf"])
    real = Page.extract_words
    empty = {"text": "", "x0": 72.0, "x1": 72.0, "top": 60.0, "bottom": 70.0}
    monkeypatch.setattr(Page, "extract_words", lambda self, **kw: [*real(self, **kw), empty])
    assert parse_pdf(fixture_bytes["simple.pdf"]) == clean


def test_a_table_page_keeps_top_to_bottom_order_and_warns_of_more_than_two_columns(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["three_column_table.pdf"])
    assert doc.source_text == (
        "PRICE SCHEDULE\nItem Quantity Price\nSteel bolt 10 0.50\nBrass nut 25 0.20\n"
        "Copper wire 5 3.10\nRubber seal 12 0.75"
    )
    assert doc.warnings == (ParseWarning(WarningCode.MORE_THAN_TWO_COLUMNS, page=1),)


def test_a_full_width_line_between_column_rows_warns_that_order_is_uncertain(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["column_uncertain.pdf"])
    assert texts(doc) == [
        "Left alpha one\nLeft alpha two",
        "Right alpha one\nRight alpha two",
        "This wide line deliberately crosses the gutter between the two columns",
        "Left beta one\nLeft beta two",
        "Right beta one\nRight beta two",
    ]
    assert doc.warnings == (ParseWarning(WarningCode.COLUMN_ORDER_UNCERTAIN, page=1),)


def word(x0: float, x1: float, top: float = 0.0) -> pdf_module._Box:
    return pdf_module._Box("w", x0, x1, top, top + 10)


def test_a_gutter_needs_text_on_both_sides_in_two_rows() -> None:
    two_words = [word(10, 100), word(140, 230)]
    assert pdf_module._gutters([two_words]) == []
    assert pdf_module._gutters([two_words, [word(10, 100, 20), word(140, 230, 20)]]) == [140]


def test_a_gap_between_rows_that_is_never_a_gap_inside_one_row_is_no_gutter() -> None:
    assert pdf_module._gutters([[word(10, 100)], [word(140, 230, 20)]]) == []


def test_the_gutter_scan_grows_with_the_words_and_not_with_their_square() -> None:
    gaps = 6_000
    rows = [[word(30.0 * n, 30.0 * n + 10, 12.0 * r) for n in range(gaps + 1)] for r in range(20)]
    started = time.perf_counter()
    edges = pdf_module._gutters(rows)
    assert len(edges) == gaps
    assert time.perf_counter() - started < 5  # about 130 s with a scan of every row per gap


# parse_pdf: decoration (A9)


def kinds(doc: ParsedDocument) -> list[str]:
    return [block.kind for block in doc.blocks]


def test_a_repeated_header_and_a_numbered_footer_are_decoration_on_every_page(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["header_footer.pdf"])
    assert kinds(doc) == ["header", "text", "footer"] * 6
    assert [b.text for b in doc.blocks if b.kind == "header"] == ["ACME SERVICES AGREEMENT"] * 6
    assert [b.text for b in doc.blocks if b.kind == "footer"] == [
        f"Page {n} of 6" for n in range(1, 7)
    ]
    assert doc.decorations == tuple((b.start, b.end) for b in doc.blocks if b.kind != "text")
    assert [dict(b.locator)["block"] for b in doc.blocks[:3]] == [1, 2, 3]
    assert doc.warnings == ()


def test_a_page_number_is_decoration_even_in_a_one_page_file(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["page_number_one_page.pdf"])
    assert [(b.kind, b.text) for b in doc.blocks][1:] == [("footer", "- 1 -")]
    assert kinds(doc)[0] == "text"
    assert len(doc.decorations) == 1


def test_a_header_on_two_pages_is_text_but_page_numbers_on_them_are_decoration(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["furniture_two_pages.pdf"])
    assert kinds(doc) == ["text", "text", "footer"] * 2
    assert [b.text for b in doc.blocks if b.text == "CONFIDENTIAL"] == ["CONFIDENTIAL"] * 2


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("header_two_of_three.pdf", "text"),  # needs all three pages
        ("header_three_of_seven.pdf", "text"),  # needs four, the half rounded up
        ("header_four_of_seven.pdf", "header"),
    ],
)
def test_a_repeated_line_needs_three_pages_and_half_the_pages_from_six(
    name: str, kind: str, fixture_bytes: dict[str, bytes]
) -> None:
    doc = parse_pdf(fixture_bytes[name])
    drafts = [b for b in doc.blocks if b.text == "DRAFT"]
    assert drafts
    assert {b.kind for b in drafts} == {kind}
    assert len(doc.decorations) == (len(drafts) if kind == "header" else 0)


def test_a_body_line_in_the_margin_is_its_own_text_block(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["body_in_margin.pdf"])
    # The paragraph in the middle of the list ends just above the bottom margin, and the last
    # line starts with a digit but is no page number.
    assert texts(doc) == [
        "PREAMBLE OF THE AGREEMENT",
        "The parties agree to the terms below and shall\nperform them in good faith at all times.",
        "The Supplier shall deliver the goods to the Customer\n"
        "at the place named in the Order and shall bear the\n"
        "risk of loss until delivery is complete.",
        "5 Fees are payable on demand",
    ]
    assert kinds(doc) == ["text"] * 4
    assert doc.decorations == ()


def test_a_page_number_that_opens_or_closes_a_page_is_decoration_outside_the_margins(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["page_numbers_off_margin.pdf"])
    assert [(b.page, b.kind, b.text) for b in doc.blocks] == [
        (1, "header", "1"),
        (
            1,
            "text",
            "The party shall comply with the first requirement\nof the Agreement without delay.",
        ),
        (
            2,
            "text",
            "The party shall comply with the second requirement\nof the Agreement without delay.",
        ),
        (2, "footer", "2"),
        (
            3,
            "text",
            "The party shall comply with the third requirement\nof the Agreement without delay.",
        ),
        (3, "text", "3"),  # between two paragraphs: neither the first nor the last row
        (
            3,
            "text",
            "The party shall keep the records of the Agreement\nfor the period it sets out.",
        ),
        (4, "header", "4"),  # a lone number in the top margin stays a header
        (5, "footer", "5"),  # a lone number elsewhere is a footer
    ]
    assert len(doc.decorations) == 4


def test_a_page_number_in_the_left_half_of_two_columns_is_read_last(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["two_column_page_number.pdf"])
    assert texts(doc) == [
        "TWO COLUMN AGREEMENT",
        "Left one alpha beta gamma\nLeft two delta epsilon\nLeft three zeta eta\n"
        "Left four theta iota",
        "Right one kappa lambda mu\nRight two nu xi omicron\nRight three pi rho sigma\n"
        "Right four tau upsilon phi",
        "1",
    ]
    assert kinds(doc) == ["text", "text", "text", "footer"]
    assert doc.warnings == ()


PAGE_NUMBERS = ["3", "Page 3", "PAGE 12 OF 40", "3/10", "- 3 -", "\N{EN DASH} 3 \N{EN DASH}"]
NOT_PAGE_NUMBERS = [
    "2024",
    "Page",
    "3 Fees",
    "Section 3",
    "1.1",
    "(a)",
    "Page 3 of",
    "Exhibit 10.1",
]


@pytest.mark.parametrize("line", PAGE_NUMBERS + NOT_PAGE_NUMBERS)
def test_page_number_shapes(line: str) -> None:
    assert bool(pdf_module._PAGE_NUMBER.fullmatch(line)) is (line in PAGE_NUMBERS)


# parse_pdf: scanned pages and partial reads (A10)


@pytest.mark.parametrize(
    "name",
    ["scanned.pdf", "scanned_stamp.pdf", "scanned_most_of_page.pdf", "scan_19_chars.pdf"],
)
def test_a_file_whose_every_page_is_scanned_is_rejected(
    name: str, fixture_bytes: dict[str, bytes]
) -> None:
    # The stamp sits in the margin, so it does not count as text on the page.
    with pytest.raises(ParseError) as exc:
        parse_pdf(fixture_bytes[name])
    assert exc.value.code == ErrorCode.SCANNED_PDF
    assert str(exc.value) == "SCANNED_PDF"


def test_one_scanned_page_among_text_pages_is_a_warning_and_a_partial_read(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["partly_scanned.pdf"])
    assert texts(doc)[:2] == [
        "1. Parties",
        "1.1 This Agreement is made between the parties named below.",
    ]
    assert doc.warnings == (ParseWarning(WarningCode.PARTIALLY_SCANNED_PDF, page=2),)
    assert doc.coverage.partial is True
    # The stamp on page 2 is a block, but page 2 has no readable text.
    assert [b.page for b in doc.blocks] == [1, 1, 2]
    assert (doc.coverage.pages_total, doc.coverage.pages_with_text) == (2, 1)


@pytest.mark.parametrize(
    ("name", "partial"),
    [
        ("scan_20_chars.pdf", True),  # no longer scanned, still too thin to trust
        ("scan_199_chars.pdf", True),
        ("scan_200_chars.pdf", False),  # a searchable scan stays usable
    ],
)
def test_a_page_image_over_a_thin_text_layer_is_partial_not_scanned(
    name: str, partial: bool, fixture_bytes: dict[str, bytes]
) -> None:
    doc = parse_pdf(fixture_bytes[name])
    assert doc.coverage.partial is partial
    assert doc.warnings == ()
    assert (len(doc.blocks), doc.coverage.pages_with_text) == (1, 1)


def test_an_image_that_covers_under_half_the_page_does_not_make_it_scanned(
    fixture_bytes: dict[str, bytes],
) -> None:
    # Most of this picture lies off the page, and only a 0.4 share of the page is covered.
    doc = parse_pdf(fixture_bytes["image_mostly_off_page.pdf"])
    assert doc.source_text == "Short cover note"
    assert doc.coverage.partial is False
    assert doc.warnings == ()


def test_a_file_of_blank_pages_has_no_text(fixture_bytes: dict[str, bytes]) -> None:
    with pytest.raises(ParseError) as exc:
        parse_pdf(fixture_bytes["all_blank.pdf"])
    assert exc.value.code == ErrorCode.NO_TEXT_FOUND


@pytest.mark.parametrize(
    ("name", "partial"),
    [("form_field.pdf", True), ("free_text.pdf", True), ("plain_annotations.pdf", False)],
)
def test_annotation_text_the_layout_cannot_see_makes_the_read_partial(
    name: str, partial: bool, fixture_bytes: dict[str, bytes]
) -> None:
    doc = parse_pdf(fixture_bytes[name])
    assert doc.coverage.partial is partial
    assert doc.warnings == ()


def test_an_owner_password_only_file_parses_like_the_plain_one(
    fixture_bytes: dict[str, bytes],
) -> None:
    plain = parse_pdf(fixture_bytes["simple.pdf"])
    assert parse_pdf(fixture_bytes["owner_only.pdf"]).source_text == plain.source_text


# parse_pdf: glyphs with no text mapping


def test_a_page_of_unmapped_glyphs_keeps_its_text_warns_and_is_partial(
    fixture_bytes: dict[str, bytes],
) -> None:
    doc = parse_pdf(fixture_bytes["unmapped_all.pdf"])
    assert doc.source_text == "(cid:65)" * 3  # never altered
    assert doc.warnings == (ParseWarning(WarningCode.UNMAPPED_GLYPHS, page=1),)
    assert doc.coverage.partial


@pytest.mark.parametrize(
    ("letters", "glyphs", "warns"),
    [(3, 1, False), (6, 2, False), (2, 1, True), (5, 2, True), (0, 1, True)],
)
def test_more_than_a_quarter_of_a_pages_glyphs_must_be_unmapped_to_warn(
    letters: int, glyphs: int, warns: bool
) -> None:
    doc = parse_pdf(unmapped_pdf((letters, glyphs)))
    assert [w.code for w in doc.warnings] == ([WarningCode.UNMAPPED_GLYPHS] if warns else [])
    assert doc.coverage.partial == warns


def test_the_share_is_worked_out_for_each_page(fixture_bytes: dict[str, bytes]) -> None:
    # Page two is 75 percent unmapped, and the file as a whole is 12.5 percent.
    doc = parse_pdf(fixture_bytes["unmapped_page_two.pdf"])
    assert doc.warnings == (ParseWarning(WarningCode.UNMAPPED_GLYPHS, page=2),)
    assert doc.coverage.partial


def test_a_word_counts_each_unmapped_glyph_once_whatever_its_length() -> None:
    word = pdf_module._Box("ab(cid:1)(cid:22)", 0, 1, 0, 1)
    assert pdf_module._unmapped_share([word]) == 0.5
    assert pdf_module._unmapped_share([]) == 0.0


# parse_pdf: limits (A11)


@pytest.fixture
def no_text_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails the test if anything reads page text or decodes a whole stream."""

    def refuse(*args: object, **kwargs: object) -> None:
        pytest.fail("text was read or a stream was decoded")

    monkeypatch.setattr(Page, "extract_words", refuse)
    monkeypatch.setattr(PDFStream, "decode", refuse)


def test_a_file_of_more_than_100_pages_is_rejected_before_any_text_is_read(
    fixture_bytes: dict[str, bytes], no_text_extraction: None
) -> None:
    with pytest.raises(ParseError) as exc:
        parse_pdf(fixture_bytes["too_many_pages.pdf"])
    assert exc.value.code == ErrorCode.TOO_MANY_PAGES


def test_exactly_100_pages_parse(fixture_bytes: dict[str, bytes]) -> None:
    doc = parse_pdf(fixture_bytes["hundred_pages.pdf"])
    assert doc.page_count == MAX_PDF_PAGES
    assert len(doc.blocks) == MAX_PDF_PAGES


@pytest.mark.parametrize(
    "name", ["bomb_content.pdf", "bomb_double_flate.pdf", "bomb_form.pdf", "bomb_encrypted.pdf"]
)
def test_a_stream_that_decodes_past_the_budget_is_rejected_without_being_decoded(
    name: str, fixture_bytes: dict[str, bytes], no_text_extraction: None
) -> None:
    assert len(fixture_bytes[name]) < 16 * 1024
    with pytest.raises(ParseError) as exc:
        parse_pdf(fixture_bytes[name])
    assert exc.value.code == ErrorCode.TOO_MUCH_TEXT


def test_forms_that_name_each_other_end_and_the_text_is_read(
    fixture_bytes: dict[str, bytes],
) -> None:
    assert parse_pdf(fixture_bytes["form_cycle.pdf"]).source_text == "Cycle ends"


def test_the_budget_counts_every_page_and_passes_exactly_at_the_limit(
    fixture_bytes: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    data = fixture_bytes["simple.pdf"]
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        total = sum(
            len(stream.get_data())
            for page in PDFPage.create_pages(pdf.doc)
            for stream in page.contents
        )
    monkeypatch.setattr(pdf_module, "MAX_DECODED_CONTENT_BYTES", total)
    assert parse_pdf(data).page_count == 2
    monkeypatch.setattr(pdf_module, "MAX_DECODED_CONTENT_BYTES", total - 1)
    with pytest.raises(ParseError) as exc:
        parse_pdf(data)
    assert exc.value.code == ErrorCode.TOO_MUCH_TEXT


def flate_stream(size: int) -> PDFStream:
    return PDFStream({"Filter": LIT("FlateDecode")}, zlib.compress(b"a" * size))


@pytest.mark.parametrize("size", [0, 1, CHUNK - 1, CHUNK, CHUNK + 1, 3 * CHUNK, 3 * CHUNK + 1])
def test_a_flate_stream_is_measured_exactly_across_chunk_boundaries(size: int) -> None:
    assert pdf_module._decoded_length(flate_stream(size), 10**9) == size


def test_a_flate_stream_is_abandoned_soon_after_it_passes_the_limit() -> None:
    measured = pdf_module._decoded_length(flate_stream(50 * CHUNK), CHUNK)
    assert CHUNK < measured <= 2 * CHUNK


@pytest.mark.parametrize(
    "filters",
    [
        ["FlateDecode", "FlateDecode"],
        ["ASCII85Decode", "FlateDecode", "FlateDecode"],
        ["FlateDecode", "LZWDecode"],
        ["RunLengthDecode", "FlateDecode"],
    ],
)
def test_a_second_growing_filter_is_over_the_budget_whatever_the_stream_holds(
    filters: list[str],
) -> None:
    stream = PDFStream({"Filter": [LIT(name) for name in filters]}, b"")
    assert pdf_module._decoded_length(stream, 10**9) > 10**9


def a85(data: bytes) -> bytes:
    return base64.a85encode(data, adobe=True)


@pytest.mark.parametrize(
    ("encode", "name"), [(a85, "ASCII85Decode"), (binascii.hexlify, "ASCIIHexDecode")]
)
def test_an_ascii_filter_in_front_of_flate_is_undone_before_measuring(
    encode: Callable[[bytes], bytes], name: str
) -> None:
    raw = encode(zlib.compress(b"a" * 100_000))
    stream = PDFStream({"Filter": [LIT(name), LIT("FlateDecode")]}, raw)
    assert pdf_module._decoded_length(stream, 10**9) == 100_000


def test_other_filters_count_their_stored_length_and_damaged_streams_do_not_raise() -> None:
    lzw = PDFStream({"Filter": LIT("LZWDecode")}, b"x" * 20)
    assert pdf_module._decoded_length(lzw, 10**9) == 20
    for name in ("FlateDecode", "ASCII85Decode"):
        damaged = PDFStream({"Filter": LIT(name)}, b"not a valid stream")
        assert pdf_module._decoded_length(damaged, 10**9) == 0


# parse_pdf: one decode budget for every stream (5-B1)

BOMB_BYTES = 256 * 1024 * 1024  # inflated: far past the budget, about 250 KB once packed
FONT = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
PAGES = {
    1: b"<< /Type /Catalog /Pages 2 0 R >>",
    2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
    b" /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
    4: b"<< /Length 44 >>\nstream\nBT /F1 12 Tf 72 720 Td (Budget probe) Tj ET\nendstream",
    5: FONT,
}


def pdf_stream(data: bytes, entries: bytes = b"") -> bytes:
    return b"<< /Length %d %s >>\nstream\n%s\nendstream" % (len(data), entries, data)


def xref_stream_pdf(
    objects: dict[int, bytes], packed: dict[int, tuple[int, int]], trailer: bytes = b""
) -> bytes:
    """Writes objects behind a cross-reference stream, which can also point into an object
    stream: packed maps an object number to its object stream and its index there."""
    out = bytearray(b"%PDF-1.7\n")
    where: dict[int, int] = {}
    for number, body in sorted(objects.items()):
        where[number] = len(out)
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = max(*objects, *packed) + 1
    where[xref] = len(out)
    rows = b"".join(
        struct.pack(">BIH", 2, *packed[n])
        if n in packed
        else struct.pack(">BIH", 1, where[n], 0)
        if n in where
        else struct.pack(">BIH", 0, 0, 65535)
        for n in range(xref + 1)
    )
    entries = b"/Type /XRef /Size %d /W [1 4 2] /Root 1 0 R %s" % (xref + 1, trailer)
    out += b"%d 0 obj\n%s\nendobj\n" % (xref, pdf_stream(rows, entries))
    out += b"startxref\n%d\n%%%%EOF\n" % where[xref]
    return bytes(out)


def bomb_stream(size: int) -> bytes:
    """An object stream that holds objects 2 and 3 of PAGES, then size spaces, as the Flate
    stream object 6."""
    head = b"2 0 3 %d " % (len(PAGES[2]) + 1)
    deflater = zlib.compressobj(9)
    chunk = b" " * (1 << 20)
    data = deflater.compress(head + PAGES[2] + b" " + PAGES[3] + b" ")
    data += b"".join(deflater.compress(chunk) for _ in range(size // len(chunk)))
    data += deflater.flush()
    return pdf_stream(
        data, b"/Type /ObjStm /N 2 /First %d /Filter /FlateDecode /Length1 100" % len(head)
    )


@pytest.fixture(scope="module")
def bomb() -> bytes:
    """Each case below reads it as something else."""
    return bomb_stream(BOMB_BYTES)


def bomb_pdf(kind: str, bomb: bytes) -> bytes:
    """The files B, C and D of the 5-0 probe, and a document whose metadata is the bomb."""
    if kind == "object_stream":  # the page tree lives in the bomb
        objects = {n: PAGES[n] for n in (1, 4, 5)} | {6: bomb}
        return xref_stream_pdf(objects, {2: (6, 0), 3: (6, 1)})
    if kind == "info":  # pdfplumber drops any error it meets while reading the metadata
        return xref_stream_pdf(PAGES | {6: bomb}, {7: (6, 0)}, b"/Info << /Title 7 0 R >>")
    font = {
        "to_unicode": FONT[:-2] + b"/ToUnicode 6 0 R >>",
        "font_file": b"<< /Type /Font /Subtype /Type1 /BaseFont /Probe /FontDescriptor 7 0 R >>",
    }[kind]
    descriptor = (
        b"<< /Type /FontDescriptor /FontName /Probe /Flags 32 /FontBBox [0 0 1000 1000]"
        b" /ItalicAngle 0 /Ascent 800 /Descent -200 /CapHeight 700 /StemV 80 /FontFile 6 0 R >>"
    )
    return xref_stream_pdf(PAGES | {5: font, 6: bomb, 7: descriptor}, {})


@pytest.fixture
def spent(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Every size taken from the decode budget, in order."""
    sizes: list[int] = []
    real = pdf_module._spend

    def record(size: int) -> None:
        sizes.append(size)
        real(size)

    monkeypatch.setattr(pdf_module, "_spend", record)
    return sizes


def refused_at_the_budget(data: bytes, spent: list[int]) -> int:
    """Parses data, checks it is refused at the first size that took the total past the decode
    budget, with nothing spent after it, and returns that size."""
    with pytest.raises(ParseError) as exc:
        parse_pdf(data)
    assert exc.value.code == ErrorCode.TOO_MUCH_TEXT
    assert sum(spent[:-1]) <= MAX_DECODED_BYTES < sum(spent)
    assert pdf_module._decode_left.get() is None  # the budget ends with the file
    return spent[-1]


@pytest.mark.parametrize("kind", ["object_stream", "to_unicode", "font_file", "info"])
def test_a_stream_outside_page_content_stops_at_the_decode_budget(
    kind: str, bomb: bytes, spent: list[int]
) -> None:
    assert refused_at_the_budget(bomb_pdf(kind, bomb), spent) <= CHUNK


def lzw_pack(pick: Callable[[int, bool], int], count: int) -> bytes:
    """Packs count LZW codes, each at the width pdfminer reads it. pick gets the table length
    and whether a clear code came last, and gives the next code."""
    bits = []
    width, length, cleared = 9, 258, True
    for _ in range(count):
        code = pick(length, cleared)
        bits.append(format(code, f"0{width}b"))
        if code == 256:
            width, length, cleared = 9, 258, True
        elif code != 257:
            if not cleared:
                length += 1
                width = {511: 10, 1023: 11, 2047: 12}.get(length, width)
            cleared = False
    joined = "".join(bits)
    joined += "0" * (-len(joined) % 8)
    return int(joined, 2).to_bytes(len(joined) // 8, "big")


def lzw_codes(*codes: int) -> bytes:
    found = iter(codes)
    return lzw_pack(lambda length, cleared: next(found), len(codes))


# A clear code, a space, then every entry made from the one before (each a space longer), then
# the longest entry, 3,839 spaces, repeated until the output is about 30 MB.
LZW_BOMB = lzw_codes(256, 32, *range(258, 4096), *[4095] * 6000)
PADDED_ROWS = (b"\x04" + bytes(1000)) * 2100  # PNG Paeth rows: 2.1 MB that pack to a few KB
A85_BOMB = b"z" * (MAX_DECODED_BYTES // pdf_module._ASCII85_COST + 1)  # each z is 4 zero bytes


@pytest.mark.parametrize(
    ("entries", "data", "last"),
    [
        (b"/Filter /LZWDecode", LZW_BOMB, 3839),
        (b"/Filter /RunLengthDecode", b"\x81 " * 250_000, 128),
        (
            b"/Filter /FlateDecode /DecodeParms << /Predictor 12 /Columns 1000 >>",
            zlib.compress(PADDED_ROWS, 9),
            pdf_module._PNG_COST * (len(PADDED_ROWS) + 1000),
        ),
        (
            b"/Filter /FlateDecode /DecodeParms << /Predictor 12 /Columns 1000000000 >>",
            zlib.compress(b"\x00 "),
            pdf_module._PNG_COST * (2 + 10**9),
        ),
    ],
    ids=["lzw", "runlength", "png_predictor", "png_columns"],
)
def test_each_decoder_stops_at_the_decode_budget(
    entries: bytes,
    data: bytes,
    last: int,
    spent: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*args: object) -> None:
        pytest.fail("the predictor ran")

    monkeypatch.setattr(pdf_module, "apply_png_predictor", refuse)
    pdf = xref_stream_pdf(PAGES | {4: pdf_stream(data, entries)}, {})
    stopped = refused_at_the_budget(pdf, spent)
    assert stopped == last if b"Predictor" in entries else stopped <= last


def test_ascii85_stops_at_the_decode_budget(spent: list[int]) -> None:
    """As page content this bomb would meet the 8 MiB content check first, since each z is four
    bytes, so it is a ToUnicode map. The stage pays for what it reads before it runs."""
    font = FONT[:-2] + b"/ToUnicode 6 0 R >>"
    stream = pdf_stream(A85_BOMB, b"/Filter /ASCII85Decode")
    pdf = xref_stream_pdf(PAGES | {5: font, 6: stream}, {})
    assert refused_at_the_budget(pdf, spent) == pdf_module._ASCII85_COST * len(A85_BOMB)


def pdfminer_flate(data: bytes) -> bytes:
    """pdfminer's Flate step: zlib.decompress, then its byte at a time fallback, then nothing."""
    try:
        return zlib.decompress(data)
    except zlib.error:
        try:
            return pdftypes.decompress_corrupted(data)
        except zlib.error:
            return b""


PACKED = zlib.compress(bytes(range(256)) * 400, 9)  # 102,400 bytes, more than one chunk


@pytest.mark.parametrize(
    "data",
    [
        PACKED,
        PACKED + b"\n",
        PACKED[: len(PACKED) // 2],
        PACKED[:-1],
        PACKED[:-4],
        PACKED[:-1] + b"\x00",
        PACKED[:-1] + b"\x00\n",
        PACKED[:-1] + b"\x00\r\n",
        PACKED[:-1] + b"\x00\r\n\n",
        PACKED[:20] + b"\xff" * 8 + PACKED[28:],
        b"",
        b"x",
        b"xy",
        b"not flate at all",
    ],
)
def test_a_flate_stream_decodes_as_pdfminer_decodes_it_without_its_fallback(
    data: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = pdfminer_flate(data)

    def refuse(data: bytes) -> bytes:
        pytest.fail("pdfminer's quadratic fallback ran")

    monkeypatch.setattr(pdftypes, "decompress_corrupted", refuse)
    assert PDFStream({"Filter": LIT("FlateDecode")}, data).get_data() == expected


def random_lzw(seed: int) -> bytes:
    rng = random.Random(seed)
    first = True

    def pick(length: int, cleared: bool) -> int:
        nonlocal first
        roll = rng.random()
        if first or roll < 0.002:
            first = False
            return 256
        if roll < 0.004:
            return 257
        if cleared or roll < 0.4:
            return rng.randrange(256)
        return rng.randrange(258, min(length, 4095) + 1)

    return lzw_pack(pick, 5000)


@pytest.mark.parametrize(
    "data",
    [
        b"\x80\x0b\x60\x50\x22\x0c\x0c\x85\x01",  # the example in the PDF reference
        lzw_codes(256, 65, *[66] * 5000),  # fills the table, then reads on at 12 bits
        lzw_codes(256, 65, 300, 66),  # a code past the table ends the data
        lzw_codes(256, 257, 65, 256, 66),
        *[random_lzw(seed) for seed in range(10)],
    ],
)
def test_lzw_decodes_as_pdfminer_decodes_it(data: bytes) -> None:
    assert pdf_module._lzw(data) == lzwdecode(data)


def random_runs(seed: int) -> bytes:
    rng = random.Random(seed)
    lengths = [rng.choice([n for n in range(256) if n != 128]) for _ in range(300)]
    return b"".join(
        bytes([n]) + rng.randbytes(n + 1 if n < 128 else 1) for n in lengths
    ) + rng.choice([b"", b"\x80", b"\x80junk"])


@pytest.mark.parametrize("seed", range(10))
def test_runlength_decodes_as_pdfminer_decodes_it(seed: int) -> None:
    data = random_runs(seed)
    assert pdf_module._runlength(data) == rldecode(data)


def test_a_run_cut_short_keeps_what_is_there() -> None:
    assert pdf_module._runlength(b"\x05ab") == b"ab"


def pdfminer_decode(stream: PDFStream) -> bytes:
    """What the pinned pdfminer's own PDFStream.decode makes of a copy of stream, from a fresh
    load of its module, since the parser replaces the method."""
    spec = importlib.util.find_spec("pdfminer.pdftypes")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    copy = PDFStream(dict(stream.attrs), stream.rawdata or b"", stream.decipher)
    copy.set_objid(7, 0)
    module.PDFStream.decode(copy)
    return copy.data or b""


TEXT = b"BT /F1 12 Tf 72 720 Td (Decode check) Tj ET " * 50
PNG_ROWS = b"".join(bytes([kind, kind, 3 * kind, 7, 200]) for kind in range(5)) * 20


def xor(objid: int, genno: int, data: bytes, attrs: object) -> bytes:
    return bytes(byte ^ 0x5A for byte in data)


@pytest.mark.parametrize(
    ("attrs", "raw", "decipher"),
    [
        ({}, TEXT, None),
        ({"Filter": LIT("FlateDecode")}, zlib.compress(TEXT), None),
        ({"Filter": LIT("FlateDecode")}, xor(7, 0, zlib.compress(TEXT), None), xor),
        ({"Filter": [LIT("ASCII85Decode"), LIT("FlateDecode")]}, a85(zlib.compress(TEXT)), None),
        ({"Filter": LIT("ASCIIHexDecode")}, binascii.hexlify(TEXT) + b">", None),
        ({"Filter": LIT("LZWDecode")}, random_lzw(99), None),
        ({"Filter": LIT("RunLengthDecode")}, random_runs(99), None),
        (
            {"Filter": LIT("FlateDecode"), "DecodeParms": {"Predictor": 12, "Columns": 4}},
            zlib.compress(PNG_ROWS),
            None,
        ),
        (
            {"Filter": LIT("FlateDecode"), "DecodeParms": {"Predictor": 2, "Columns": 4}},
            zlib.compress(bytes(range(200))),
            None,
        ),
        ({"Filter": LIT("DCTDecode")}, b"\xff\xd8 stored as is", None),
    ],
    ids=[
        "plain",
        "flate",
        "deciphered",
        "a85_flate",
        "hex",
        "lzw",
        "runlength",
        "png",
        "tiff",
        "dct",
    ],
)
def test_a_stream_decodes_as_the_pinned_pdfminer_decodes_it(
    attrs: dict[str, object], raw: bytes, decipher: Callable[..., bytes] | None
) -> None:
    stream = PDFStream(dict(attrs), raw, decipher)
    stream.set_objid(7, 0)
    expected = pdfminer_decode(stream)  # before get_data, which drops the stored bytes
    assert stream.get_data() == expected


def test_a_fax_image_stays_as_stored() -> None:
    # pdfminer's fax decoder took 128 s to make 20 MB of rows from these 200 bytes
    params = {"K": -1, "Columns": 100_000}
    stream = PDFStream({"Filter": LIT("CCITTFaxDecode"), "DecodeParms": params}, b"\xff" * 200)
    assert stream.get_data() == b"\xff" * 200


def test_the_decoder_stands_in_for_the_one_in_the_pinned_pdfminer() -> None:
    # _decode follows PDFStream.decode of this version. Compare the two again before moving it.
    assert pdfminer.__version__ == "20260107"
    assert PDFStream.decode is pdf_module._decode
    assert "decode" in PDFStream.get_data.__code__.co_names


def test_thirty_pages_with_every_stream_in_ascii85_then_flate_parse_inside_the_budget(
    spent: list[int],
) -> None:
    assert parse_pdf(ascii85_pdf(30)).page_count == 30
    assert sum(spent) < MAX_DECODED_BYTES


# parse_pdf: a work budget for interpretation (5-B2)


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch) -> list[pdf_module._Work]:
    """The interpreter's work on each file read, in order."""
    made: list[pdf_module._Work] = []
    real = pdf_module._Work

    def record() -> pdf_module._Work:
        made.append(real())
        return made[-1]

    monkeypatch.setattr(pdf_module, "_Work", record)
    return made


FORM = b"/Type /XObject /Subtype /Form /BBox [0 0 612 792]"
IMAGE = pdf_stream(
    b"\x00",
    b"/Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray"
    b" /BitsPerComponent 8",
)


def glyphs(count: int) -> bytes:
    """count one-glyph text runs, each placed on its own: 2 * count + 3 operators."""
    runs = b"".join(b"1 0 0 1 %d %d Tm (x) Tj " % (i % 600, i % 790) for i in range(count))
    return b"BT /F1 1 Tf " + runs + b"ET"


def packed(data: bytes, entries: bytes = b"") -> bytes:
    return pdf_stream(zlib.compress(data, 9), entries + b" /Filter /FlateDecode")


def form(content: bytes, resources: bytes = b"/Font << /F1 5 0 R >>") -> bytes:
    return packed(content, FORM + b" /Resources << " + resources + b" >>")


def drawing_pdf(
    content: bytes, fm1: bytes = IMAGE, pages: int = 1, contents: bytes = b"4 0 R"
) -> bytes:
    """pages pages that each run contents, the content stream 4 by default, which holds
    content. fm1 is the XObject /Fm1, object 6."""
    kids = b" ".join(b"%d 0 R" % (10 + n) for n in range(pages))
    page = (
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %s"
        b" /Resources << /Font << /F1 5 0 R >> /XObject << /Fm1 6 0 R >> >> >>" % contents
    )
    tree = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, pages)
    objects = {1: PAGES[1], 2: tree, 4: packed(content), 5: FONT, 6: fm1}
    return xref_stream_pdf(objects | {10 + n: page for n in range(pages)}, {})


# The content stream runs twice, and draws the form 3 times each run: 36 operators in all, 28
# of them run again, and 6 draws.
COUNTED_FORM = form(b"BT /F1 12 Tf 72 720 Td (Counted) Tj ET")
COUNTED = drawing_pdf(b"/Fm1 Do /Fm1 Do /Fm1 Do\n", COUNTED_FORM, contents=b"[4 0 R 4 0 R]")


LIMITS = {
    "operators": "MAX_OPERATORS",
    "page": "MAX_PAGE_OPERATORS",
    "replayed": "MAX_REPLAYED_OPERATORS",
    "draws": "MAX_DRAWS",
}


def counts(work: pdf_module._Work) -> dict[str, int]:
    return {
        "operators": work.operators,
        "page": work.operators - work.page_start,
        "replayed": work.replayed,
        "draws": work.draws,
    }


def refused_at_a_work_limit(data: bytes, work: list[pdf_module._Work]) -> str:
    """Parses data, checks it is refused at the first operator past one work limit with every
    other count inside its own, and names that limit."""
    with pytest.raises(ParseError) as exc:
        parse_pdf(data)
    assert exc.value.code == ErrorCode.TOO_MUCH_TEXT
    assert pdf_module._work.get() is None  # the count ends with the file
    reached = counts(work[-1])
    limits = {name: getattr(pdf_module, constant) for name, constant in LIMITS.items()}
    over = [name for name in limits if reached[name] > limits[name]]
    assert len(over) == 1
    assert reached[over[0]] == limits[over[0]] + 1
    return over[0]


def test_operators_runs_again_and_draws_are_counted_exactly(work: list[pdf_module._Work]) -> None:
    parse_pdf(COUNTED)
    assert counts(work[-1]) == {"operators": 36, "page": 36, "replayed": 28, "draws": 6}


def test_the_last_operator_of_a_stream_counts_with_the_stream_that_follows(
    work: list[pdf_module._Work],
) -> None:
    # pdfminer's lexer opens the next stream to see where a token with no byte after it ends, so
    # the count is off by one at such a boundary. That is one operator in either direction.
    bare = drawing_pdf(b"/Fm1 Do /Fm1 Do /Fm1 Do", COUNTED_FORM, contents=b"[4 0 R 4 0 R]")
    parse_pdf(bare)
    assert counts(work[-1]) == {"operators": 36, "page": 36, "replayed": 29, "draws": 6}


@pytest.mark.parametrize(
    ("limit", "count"),
    [
        ("MAX_OPERATORS", 36),
        ("MAX_PAGE_OPERATORS", 36),
        ("MAX_REPLAYED_OPERATORS", 28),
        ("MAX_DRAWS", 6),
    ],
)
def test_each_work_limit_passes_exactly_at_its_count(
    limit: str, count: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pdf_module, limit, count)
    assert parse_pdf(COUNTED).page_count == 1
    monkeypatch.setattr(pdf_module, limit, count - 1)
    with pytest.raises(ParseError) as exc:
        parse_pdf(COUNTED)
    assert exc.value.code == ErrorCode.TOO_MUCH_TEXT


def test_a_form_that_draws_itself_is_still_cut_off_and_its_text_read(
    work: list[pdf_module._Work],
) -> None:
    # File H of the 5-0 probe. pdfminer refuses the inner draw, which is counted and runs nothing.
    loop = form(b"/Fm1 Do", b"/XObject << /Fm1 6 0 R >>")
    data = drawing_pdf(b"BT /F1 12 Tf 72 720 Td (Loop ends) Tj ET /Fm1 Do", loop)
    assert parse_pdf(data).source_text == "Loop ends"
    assert counts(work[-1]) == {"operators": 7, "page": 7, "replayed": 0, "draws": 2}


@pytest.mark.parametrize(
    ("build", "stopped"),
    [
        # file N of the 5-0 probe: one form of 200 glyphs, drawn 200 times
        (lambda: drawing_pdf(b"/Fm1 Do " * 200, form(glyphs(200))), "replayed"),
        # file O: 100 pages that share one content stream of 1,000 glyphs
        (lambda: drawing_pdf(glyphs(1000), pages=100), "replayed"),
        # one content stream listed 200 times in a page's contents
        (lambda: drawing_pdf(glyphs(200), contents=b"[%s]" % (b"4 0 R " * 200)), "replayed"),
        # the first page of file I: one page of unique operators past the page limit
        (lambda: drawing_pdf(glyphs(MAX_PAGE_OPERATORS // 2)), "page"),
        # an empty form, and an image, drawn past the draw limit
        (lambda: drawing_pdf(b"/Fm1 Do " * (2 * MAX_DRAWS), form(b"")), "draws"),
        (lambda: drawing_pdf(b"/Fm1 Do " * (2 * MAX_DRAWS)), "draws"),
    ],
    ids=[
        "form_drawn_again",
        "shared_by_pages",
        "listed_again",
        "dense_page",
        "empty_form",
        "image",
    ],
)
def test_interpretation_stops_at_the_first_operator_past_a_work_limit(
    build: Callable[[], bytes], stopped: str, work: list[pdf_module._Work]
) -> None:
    assert refused_at_a_work_limit(build(), work) == stopped


def test_the_operator_backstop_stops_a_file_inside_every_other_limit(
    work: list[pdf_module._Work], monkeypatch: pytest.MonkeyPatch
) -> None:
    # At its real size the backstop takes 1.23 million operators to reach, seconds in a test.
    monkeypatch.setattr(pdf_module, "MAX_OPERATORS", 1000)
    assert refused_at_a_work_limit(drawing_pdf(glyphs(600)), work) == "operators"


def test_the_counting_parser_stands_in_for_the_one_in_the_pinned_pdfminer() -> None:
    # _CountedParser relies on execute making its parser from the module's PDFContentParser, on
    # fillfp opening each stream and on do_keyword seeing each operator. The exact count above
    # fails if the last two move. Compare the three again before moving the pin.
    assert pdfminer.__version__ == "20260107"
    assert pdfinterp.PDFContentParser is pdf_module._CountedParser
    assert "PDFContentParser" in pdfinterp.PDFPageInterpreter.execute.__code__.co_names


def inline_outcome(parser: type, streams: list[bytes], target: bytes) -> object:
    """What get_inline_data gives for streams, or the name of the error it raises."""
    try:
        return parser([PDFStream({}, data) for data in streams]).get_inline_data(0, target)
    except Exception as error:
        return type(error).__name__


def inline_cases() -> list[tuple[list[bytes], bytes]]:
    rng = random.Random(5)
    cases: list[tuple[list[bytes], bytes]] = [
        ([b"abc EI "], b"EI"),
        ([b"abc EI\r\n EI "], b"EI"),
        ([b"abc\r\nEI "], b"EI"),
        ([b"EEI EIx EEI "], b"EI"),
        ([b"E" * 5000 + b" EI "], b"EI"),  # past one buffer of the lexer
        ([b"ab E", b"I cd EI "], b"EI"),  # data and the end mark cross a stream
        ([b"abc~>def"], b"~>"),
        ([b"abc~ >~> "], b"~>"),
        ([b"EI"], b"EI"),  # the end mark is the last byte: no space after it
        ([b"no end mark"], b"EI"),
        ([b""], b"EI"),
    ]
    for _ in range(60):
        marks = rng.choice([b"EI", b"~>"])
        alphabet = marks + b" \r\nxE~>"
        body = bytes(rng.choice(alphabet) for _ in range(rng.randrange(0, 9000)))
        cases.append(([body[: len(body) // 2], body[len(body) // 2 :]], marks))
    return cases


@pytest.mark.parametrize(("streams", "target"), inline_cases())
def test_inline_image_data_is_read_as_pdfminer_reads_it(
    streams: list[bytes], target: bytes
) -> None:
    ours = inline_outcome(pdf_module._CountedParser, streams, target)
    assert ours == inline_outcome(pdf_module.PDFContentParser, streams, target)


def test_inline_image_data_of_false_ends_is_read_in_linear_time() -> None:
    # A hang guard, not a timing. pdfminer's own takes 2.6 s for 400,000 of these bytes on
    # Windows and four times that for twice as many, so over 30 s for this. This one takes 1 s.
    data = b"E" * 1_500_000 + b" EI "
    start = time.perf_counter()
    assert pdf_module._CountedParser([PDFStream({}, data)]).get_inline_data(0)[1] == data[:-3]
    assert time.perf_counter() - start < 10.0


# parse_pdf: the rest of pdfminer's Python work, priced (5-B2)


@pytest.fixture
def charged(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Every price charged to the work count, in order."""
    prices: list[int] = []
    real = pdf_module._charge

    def record(nanoseconds: int) -> None:
        prices.append(nanoseconds)
        real(nanoseconds)

    monkeypatch.setattr(pdf_module, "_charge", record)
    return prices


def refused_at_the_price_limit(data: bytes, charged: list[int]) -> int:
    """Parses data, checks it is refused at the first price that took the priced work past its
    limit, with nothing charged after it, and returns that price."""
    with pytest.raises(ParseError) as exc:
        parse_pdf(data)
    assert exc.value.code == ErrorCode.TOO_MUCH_TEXT
    assert sum(charged[:-1]) <= MAX_PRICED_NANOSECONDS < sum(charged)
    assert pdf_module._work.get() is None
    return charged[-1]


def bfchar(count: int) -> bytes:
    """A Unicode map of count one-to-one entries, 100 to a block, 14 bytes an entry."""
    blocks = (
        b"%d beginbfchar\n" % len(chunk)
        + b"".join(b"<%04X> <0041>\n" % (n % 65536) for n in chunk)
        + b"endbfchar\n"
        for chunk in (range(start, min(start + 100, count)) for start in range(0, count, 100))
    )
    return b"begincmap\n" + b"".join(blocks) + b"endcmap"


def mapped_pdf(cmap: bytes, fonts: int = 1, content: bytes = PAGES[4]) -> bytes:
    """One page whose fonts F1 to F<fonts> all take their Unicode map from cmap, object 6."""
    names = b" ".join(b"/F%d %d 0 R" % (n + 1, 10 + n) for n in range(fonts))
    page = PAGES[3].replace(b"/F1 5 0 R", names)
    font = FONT[:-2] + b"/ToUnicode 6 0 R >>"
    objects = PAGES | {3: page, 4: content, 6: packed(cmap)}
    return xref_stream_pdf(objects | {10 + n: font for n in range(fonts)}, {})


def test_a_unicode_map_is_priced_by_its_bytes_before_it_is_parsed(charged: list[int]) -> None:
    cmap = bfchar(MAX_PRICED_NANOSECONDS // pdf_module._CMAP_NS // 14 + 1000)
    price = pdf_module._CMAP_NS * len(cmap)
    assert refused_at_the_price_limit(mapped_pdf(cmap), charged) == price


def test_a_unicode_map_is_priced_again_for_each_font_built_from_it(charged: list[int]) -> None:
    cmap = bfchar(5000)
    price = pdf_module._CMAP_NS * len(cmap)
    last = refused_at_the_price_limit(mapped_pdf(cmap, fonts=1000), charged)
    assert last in (price, pdf_module._FONT_NS)
    assert charged.count(price) <= MAX_PRICED_NANOSECONDS // price + 1


@pytest.mark.parametrize(
    "ranges",
    [
        b"1 beginbfrange <00000000> <001FFFFF> <0041> endbfrange",
        b"1 begincidrange <00000000> <001FFFFF> 0 endcidrange",
    ],
    ids=["bfrange", "cidrange"],
)
def test_a_map_range_is_priced_by_its_entries_before_it_adds_them(
    ranges: bytes, charged: list[int]
) -> None:
    cmap = b"begincmap " + ranges + b" endcmap"
    price = pdf_module._RANGE_NS * 2**21  # past the limit, and small enough to add if unpriced
    assert refused_at_the_price_limit(mapped_pdf(cmap), charged) == price


def test_a_cid_range_pdfminer_skips_is_not_priced(charged: list[int]) -> None:
    # The first bytes differ, so pdfminer skips the range, as it does one whose ends differ in
    # length. Only the last four bytes of the others count.
    skipped = b"1 begincidrange <0000000000> <0100000000> 0 endcidrange"
    short = b"1 begincidrange <00> <0000000001> 0 endcidrange"
    small = b"1 begincidrange <0100000000> <0100000009> 0 endcidrange"
    cmap = b"begincmap " + skipped + b" " + short + b" " + small + b" endcmap"
    assert parse_pdf(mapped_pdf(cmap)).page_count == 1
    assert pdf_module._RANGE_NS * 10 in charged  # one charge for the keyword, the small range only


def test_a_map_range_still_maps_the_text() -> None:
    # A range given as an array adds no more entries than the array holds.
    cmap = b"begincmap 2 beginbfrange <41> <41> <0042> <43> <FF> [<0044>] endbfrange endcmap"
    content = pdf_stream(b"BT /F1 12 Tf 72 720 Td (AC) Tj ET")
    assert parse_pdf(mapped_pdf(cmap, content=content)).source_text == "BD"


def test_an_object_stream_is_priced_by_its_bytes_before_it_is_parsed(charged: list[int]) -> None:
    head = b"2 0 3 %d " % (len(PAGES[2]) + 1)
    padding = b"0 " * (MAX_PRICED_NANOSECONDS // pdf_module._OBJSTM_NS // 2 + 1)
    data = head + PAGES[2] + b" " + PAGES[3] + b" " + padding
    objstm = packed(data, b"/Type /ObjStm /N 2 /First %d" % len(head))
    pdf = xref_stream_pdf({n: PAGES[n] for n in (1, 4, 5)} | {6: objstm}, {2: (6, 0), 3: (6, 1)})
    assert refused_at_the_price_limit(pdf, charged) == pdf_module._OBJSTM_NS * len(data)


def test_a_form_of_direct_fonts_is_priced_for_each_build_at_each_draw(
    charged: list[int],
) -> None:
    fonts = b" ".join(b"/G%d %s" % (n, FONT) for n in range(100))
    data = drawing_pdf(b"/Fm1 Do " * 1000, form(b"n", b"/Font << %s >>" % fonts))
    last = refused_at_the_price_limit(data, charged)
    assert last in (pdf_module._FONT_NS, pdf_module._RESOURCE_NS * 100)


def test_a_form_of_many_resources_is_priced_for_them_at_each_draw(charged: list[int]) -> None:
    spaces = b" ".join(b"/C%d /DeviceRGB" % n for n in range(10_000))
    data = drawing_pdf(b"/Fm1 Do " * 1000, form(b"n", b"/ColorSpace << %s >>" % spaces))
    assert refused_at_the_price_limit(data, charged) == pdf_module._RESOURCE_NS * 10_000


def cid_pdf(widths: bytes) -> bytes:
    """One page with a Type 0 font whose descendant holds widths, its /W or its /W2."""
    descendant = (
        b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Probe /CIDSystemInfo"
        b" << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> " + widths + b" >>"
    )
    font = (
        b"<< /Type /Font /Subtype /Type0 /BaseFont /Probe /Encoding /Identity-H"
        b" /DescendantFonts [" + descendant + b"] >>"
    )
    return xref_stream_pdf(PAGES | {5: font}, {})


@pytest.mark.parametrize(
    "widths",
    [b"/W [0 2097151 1000]", b"/W2 [0 2097151 1000 0 880]"],
    ids=["horizontal", "vertical"],
)
def test_a_width_range_is_priced_by_the_codes_it_names_before_it_adds_them(
    widths: bytes, charged: list[int]
) -> None:
    assert refused_at_the_price_limit(cid_pdf(widths), charged) == pdf_module._RANGE_NS * 2**21


def test_width_entries_are_counted_as_pdfminer_adds_them() -> None:
    entries = pdf_module._range_entries
    plain = [0, 10, 500, 11, [600, 700], 20, 29, 800]
    assert entries(plain, 3) == len(pdffont.get_widths(plain)) == 11 + 2 + 10
    vertical = [5, [10, 20, 30, 40, 50, 60], 8, 9, 700, 0, 880]
    assert entries(vertical, 5) == len(pdffont.get_widths2(vertical)) == 2 + 2
    assert entries([0, 4294967295, 1000, 0, 880], 5) == 2**32
    assert entries([10, 5, 500], 3) == 0  # a range that runs backward adds none
    assert entries([0.5, 10, 500], 3) == 0  # a range with an end that is no integer is skipped
    assert entries(None, 3) == entries(7, 3) == 0


def test_a_width_list_held_by_reference_is_priced_as_pdfminer_resolves_it() -> None:
    # get_widths resolves each item of /W and get_widths2 leaves a reference as it is.
    class Document:
        def getobj(self, objid: int) -> list[int]:
            return [10, 20, 30, 40, 50, 60]

    reference = pdftypes.PDFObjRef(Document(), 12)  # type: ignore[arg-type]
    assert pdf_module._range_entries([0, reference], 3) == len(pdffont.get_widths([0, reference]))
    assert pdf_module._range_entries([0, reference], 3) == 6
    assert pdf_module._range_entries([0, reference], 5) == len(pdffont.get_widths2([0, reference]))
    assert pdf_module._range_entries([0, reference], 5) == 0


def truetype_pdf(cmap: bytes) -> bytes:
    """One page whose CID font has no Unicode map, so pdfminer reads one from an embedded
    TrueType program that holds only this cmap subtable (Unicode, platform 0)."""
    table = struct.pack(">HH", 0, 1) + struct.pack(">HHL", 0, 3, 12) + cmap
    program = b"\x00\x01\x00\x00" + struct.pack(">HHHH", 1, 16, 0, 0)
    program += struct.pack(">4sLLL", b"cmap", 0, 28, len(table)) + table
    return truetype_program_pdf(program)


def truetype_program_pdf(program: bytes, fonts: int = 1) -> bytes:
    """One page whose CID fonts, F1 to F<fonts>, have no Unicode map and share this TrueType
    program, so each build reads it again."""
    descriptor = (
        b"<< /Type /FontDescriptor /FontName /Probe /Flags 4 /FontBBox [0 0 1000 1000]"
        b" /ItalicAngle 0 /Ascent 800 /Descent -200 /CapHeight 700 /StemV 80 /FontFile2 6 0 R >>"
    )
    descendant = (
        b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Probe /FontDescriptor 7 0 R"
        b" /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> >>"
    )
    font = (
        b"<< /Type /Font /Subtype /Type0 /BaseFont /Probe /Encoding /Identity-H"
        b" /DescendantFonts [" + descendant + b"] >>"
    )
    stream = packed(program, b"/Length1 %d" % len(program))
    others = range(2, fonts + 1)
    names = b"/F1 5 0 R" + b"".join(b" /F%d %d 0 R" % (n, 10 + n) for n in others)
    page = PAGES[3].replace(b"/F1 5 0 R", names)
    objects = PAGES | {3: page, 5: font, 6: stream, 7: descriptor}
    return xref_stream_pdf(objects | {10 + n: font for n in others}, {})


# One subtable of each format that pdfminer reads, each with at least 256 entries. Format 12 is one
# group of every code and format 4 one segment of every code up to 0xFFFF. In formats 2, 6 and 10
# the entries come from the data. Subtables and subheaders can share bytes, so that bounds nothing.
TRUETYPE_CMAPS = {
    "format_0": struct.pack(">HHH", 0, 262, 0) + bytes(256),
    "format_2": struct.pack(">HHH", 2, 0, 0)
    + bytes(512)
    + struct.pack(">HHhH", 0, 300, 0, 2)
    + bytes(600),
    "format_4": struct.pack(">HHHHHHH", 4, 0, 0, 2, 0, 0, 0)
    + struct.pack(">HHHhH", 0xFFFF, 0, 0, 0, 0),
    "format_6": struct.pack(">HHHHH", 6, 0, 0, 0, 300) + bytes(600),
    "format_10": struct.pack(">HHIIII", 10, 0, 0, 0, 0, 300) + bytes(600),
    "format_12": struct.pack(">HHIII", 12, 0, 28, 0, 1) + struct.pack(">III", 0, 2**21 - 1, 0),
}


@pytest.mark.parametrize("cmap", list(TRUETYPE_CMAPS.values()), ids=list(TRUETYPE_CMAPS))
def test_a_truetype_cmap_is_priced_for_each_entry_as_it_is_added(
    cmap: bytes, charged: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    price = MAX_PRICED_NANOSECONDS // 100  # at the real price, a test would add a million
    monkeypatch.setattr(pdf_module, "_RANGE_NS", price)
    assert refused_at_the_price_limit(truetype_pdf(cmap), charged) == price
    assert 90 < charged.count(price) < 110


def listed_pdf(entries: bytes, draws: int = 1000) -> bytes:
    """A form of one font written inline, drawn `draws` times, so pdfminer builds the font and
    walks its lists at every draw."""
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Probe %s >>" % entries
    return drawing_pdf(b"/Fm1 Do " * draws, form(b"n", b"/Font << /G0 %s >>" % font))


FONT_LISTS = {
    "widths": b"/Widths [%s]" % (b"500 " * 10_000),
    "nested_widths": b"/Widths [%s]" % (b"[%s] " % (b"1 " * 100) * 100),
    "differences": b"/Widths [] /Encoding << /Differences [%s] >>" % (b"/A " * 10_000),
    "bounding_box": b"/Widths [] /FontDescriptor << /FontBBox [%s] >>" % (b"1 " * 10_000),
}


@pytest.mark.parametrize("entries", list(FONT_LISTS.values()), ids=list(FONT_LISTS))
def test_a_font_is_priced_by_the_lists_it_walks_at_each_build(
    entries: bytes, charged: list[int]
) -> None:
    # 401 KB of inline fonts that name one list of 100,000 widths ran to the parse kill.
    refused_at_the_price_limit(listed_pdf(entries), charged)
    assert sum(charged) < MAX_PRICED_NANOSECONDS + pdf_module._ITEM_NS * 10_000


def test_a_glyph_name_is_priced_by_its_length(charged: list[int]) -> None:
    name = b"A_" * 50_000
    entries = b"/Widths [] /Encoding << /Differences [/%s] >>" % name
    assert refused_at_the_price_limit(listed_pdf(entries), charged) > 0
    assert pdf_module._NAME_NS * len(name) in charged


def test_a_font_that_lists_itself_is_refused() -> None:
    pdf = xref_stream_pdf(PAGES | {5: FONT[:-2] + b"/Widths 9 0 R >>", 9: b"[9 0 R 9 0 R]"}, {})
    with pytest.raises(ParseError):
        parse_pdf(pdf)


def test_a_truetype_program_is_priced_for_each_read_of_it(
    charged: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A segment that maps nothing adds no entry, and subtables can share it, so one build of a
    # 3 KB file's font could run for minutes.
    price = MAX_PRICED_NANOSECONDS // 5
    monkeypatch.setattr(pdf_module, "_READ_NS", price)
    monkeypatch.setattr(pdf_module, "_READ_BYTE_NS", 0)
    assert refused_at_the_price_limit(truetype_pdf(TRUETYPE_CMAPS["format_0"]), charged) == price
    assert charged.count(price) == 5


def wide_tree_pdf(keys: int, children: int) -> bytes:
    """A page tree node of `keys` extra keys, which pdfminer walks once for each child."""
    entries = b" ".join(b"/K%d 0" % n for n in range(keys))
    kids = b" ".join(b"%d 0 R" % n for n in range(1000, 1000 + children))
    tree = b"<< /Type /Pages /Kids [3 0 R %s] /Count 1 %s >>" % (kids, entries)
    return xref_stream_pdf(PAGES | {2: tree}, {})


def test_a_page_tree_node_is_priced_by_its_keys_for_each_child(
    charged: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 200,000 keys and 20,000 children, 2 MB, ran to the parse kill.
    price = MAX_PRICED_NANOSECONDS // 100 // 1000
    monkeypatch.setattr(pdf_module, "_KEY_NS", price)
    assert refused_at_the_price_limit(wide_tree_pdf(1000, 200), charged) == price * 1003


def test_a_resource_entry_pdfminer_does_not_read_is_not_priced(charged: list[int]) -> None:
    # A form's resources hold 10,000 graphics states, which init_resources never reads.
    states = b" ".join(b"/G%d << >>" % n for n in range(10_000))
    content = b"BT /F1 12 Tf 72 720 Td (ok) Tj ET " + b"/Fm1 Do " * 20
    data = drawing_pdf(content, form(b"n", b"/ExtGState << %s >>" % states))
    assert parse_pdf(data).page_count == 1
    assert max(charged) < pdf_module._RESOURCE_NS * 10_000


def type1_pdf(program: bytes) -> bytes:
    """One page whose font is a Type 1 with no /Encoding, so pdfminer reads it from program."""
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Probe /FontDescriptor 7 0 R >>"
    descriptor = (
        b"<< /Type /FontDescriptor /FontName /Probe /Flags 32 /FontBBox [0 0 1000 1000]"
        b" /ItalicAngle 0 /Ascent 800 /Descent -200 /CapHeight 700 /StemV 80 /FontFile 6 0 R >>"
    )
    stream = packed(program, b"/Length1 %d" % len(program))
    return xref_stream_pdf(PAGES | {5: font, 6: stream, 7: descriptor}, {})


def test_a_type1_program_is_priced_by_its_bytes_before_it_is_parsed(charged: list[int]) -> None:
    program = b"[]" * (MAX_PRICED_NANOSECONDS // pdf_module._TYPE1_NS // 2 + 1000)
    price = pdf_module._TYPE1_NS * len(program)
    assert refused_at_the_price_limit(type1_pdf(program), charged) == price


def test_each_content_stream_opened_is_priced(
    charged: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Streams of one blank each hold no operator, so only their opening costs anything.
    price = MAX_PRICED_NANOSECONDS // 4
    monkeypatch.setattr(pdf_module, "_OPEN_NS", price)
    contents = b"[" + b" ".join(b"%d 0 R" % (20 + n) for n in range(10)) + b"]"
    blanks = {20 + n: pdf_stream(b" ") for n in range(10)}
    data = xref_stream_pdf(PAGES | {3: PAGES[3].replace(b"4 0 R", contents)} | blanks, {})
    assert refused_at_the_price_limit(data, charged) == price
    assert charged.count(price) == 4  # the fourth takes the font and resources past the limit


def index_pdf(empty: int, misses: int) -> bytes:
    """A page tree that names the missing object 99 `misses` times, behind a cross-reference
    stream whose /Index holds `empty` ranges of no entry after the real one."""
    kids = b"<< /Type /Pages /Kids [3 0 R %s] /Count 1 >>" % (b"99 0 R " * misses)
    return xref_stream_pdf(PAGES | {2: kids}, {}, b"/Index [0 7 %s]" % (b"0 0 " * empty))


def looping_pdf(numbers: int) -> bytes:
    """PAGES behind a cross-reference stream whose /Prev is its own offset, with a dictionary
    of `numbers` numbers to parse."""
    at = xref_stream_pdf(PAGES, {}).index(b"6 0 obj")  # the trailer does not move it
    return xref_stream_pdf(PAGES, {}, b"/Prev %d /X [%s]" % (at, b"0 " * numbers))


def repeated_section_pdf(times: int) -> bytes:
    """PAGES, then a large cross-reference stream behind `times` blanks, then `times` small
    sections, each of which names the large one through a different blank."""
    base = xref_stream_pdf(PAGES, {})
    out = bytearray(base) + b" " * times
    large = len(out)
    entries = b"/Type /XRef /Size 0 /W [1 4 2] /X [%s]" % (b"0 " * 10_000)
    out += b"7 0 obj\n%s\nendobj\n" % pdf_stream(b"", entries)
    previous = base.index(b"6 0 obj")
    for blank in range(times):
        at = len(out)
        trailer = b"<< /Size 1 /XRefStm %d /Prev %d >>" % (large - blank, previous)
        out += b"xref\n0 0\ntrailer\n%s\n" % trailer
        previous = at
    return bytes(out + b"startxref\n%d\n%%%%EOF\n" % previous)


def stray_pdf(filler: bytes, entries: dict[int, int], kids: bytes, extra: bytes = b"") -> bytes:
    """PAGES with kids added to the page tree, then filler, then a cross-reference section that
    points the object numbers of entries into the filler, at these offsets. extra joins the
    trailer."""
    pages = b"<< /Type /Pages /Kids [3 0 R %s] /Count 1 >>" % kids
    base = xref_stream_pdf(PAGES | {2: pages}, {})
    rows = b"".join(b"%d 1\n%010d 00000 n \n" % (n, len(base) + at) for n, at in entries.items())
    trailer = b"<< /Size 1000 /Root 1 0 R /Prev %d %s >>" % (base.index(b"6 0 obj"), extra)
    section = b"xref\n%strailer\n%s\nstartxref\n%d\n%%%%EOF\n"
    return base + filler + section % (rows, trailer, len(base) + len(filler))


def runaway_pdf(references: int) -> bytes:
    """Object 99 points at numbers with no "obj" among them, which pdfminer reads to the end of
    the file each time the page tree names it."""
    return stray_pdf(b"0 " * 20_000, {99: 0}, b"99 0 R " * references)


def nested_pdf(objects: int) -> bytes:
    """Objects that each begin inside the one before, so each parse reads the rest again."""
    heads = [b"%d 0 obj [ " % n for n in range(100, 100 + objects)]
    starts = accumulate(map(len, heads), initial=0)
    entries = dict(zip(range(100, 100 + objects), starts, strict=False))
    filler = b"".join(heads) + b"0 " * 20_000 + b"] " * objects
    return stray_pdf(filler, entries, b"".join(b"%d 0 R " % n for n in entries))


def runaway_info_pdf(keys: int) -> bytes:
    """Information keys that each name an object whose entry points at numbers with no "obj"."""
    entries = dict.fromkeys(range(100, 100 + keys), 0)
    info = b" ".join(b"/K%d %d 0 R" % (n, n) for n in entries)
    return stray_pdf(b"0 " * 20_000, entries, b"", b"/Info << %s >>" % info)


def test_the_document_information_is_left_after_one_value_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # pdfplumber catches what each key raises and goes on to the next, so 100 keys that each sent
    # the parser to the end of a 9 MB file ran to the parse kill.
    read: list[int] = []
    real = pdf_module._parse_object
    monkeypatch.setattr(
        pdf_module,
        "_parse_object",
        lambda doc, pos, objid: read.append(objid) or real(doc, pos, objid),
    )
    with pytest.raises(ParseError) as exc:
        parse_pdf(runaway_info_pdf(30))
    assert exc.value.code == ErrorCode.MALFORMED_FILE
    assert 1 <= len([objid for objid in read if objid >= 100]) <= 3


@pytest.mark.parametrize("build", [runaway_pdf, nested_pdf])
def test_objects_are_parsed_up_to_twice_the_file(build: Callable[[int], bytes]) -> None:
    # A failed lookup is never kept, and an entry can point inside another object.
    assert parse_pdf(build(0)).page_count == 1
    with pytest.raises(ParseError) as exc:
        parse_pdf(build(100))
    assert exc.value.code == ErrorCode.MALFORMED_FILE


def test_a_lookup_is_priced_by_the_ranges_it_walks(
    charged: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    # pdfminer walks every /Index range to find one object and keeps no failed lookup: 200,000
    # empty ranges and 5,000 names of a missing object, 835 KB, ran to the parse kill.
    price = MAX_PRICED_NANOSECONDS // 100 // 1001
    monkeypatch.setattr(pdf_module, "_INDEX_NS", price)
    last = refused_at_the_price_limit(index_pdf(1000, 200), charged)
    assert last == pdf_module._LOOKUP_NS + price * 1001


def test_a_lookup_in_a_classic_table_is_priced_too(charged: list[int]) -> None:
    parse_pdf(_raw_pdf(PAGES))
    assert pdf_module._LOOKUP_NS in charged


def test_a_cross_reference_section_that_names_itself_is_read_once() -> None:
    # pdfminer followed such a /Prev until Python refused to recurse further, and parsed the
    # section at every turn: a 200 KB file ran to the parse kill.
    assert parse_pdf(looping_pdf(100)).page_count == 1


def test_cross_reference_sections_are_read_up_to_twice_the_file() -> None:
    assert parse_pdf(repeated_section_pdf(1)).page_count == 1
    with pytest.raises(ParseError) as exc:
        parse_pdf(repeated_section_pdf(3))
    assert exc.value.code == ErrorCode.MALFORMED_FILE


def pageless_pdf(entries: int) -> bytes:
    """A catalog with no /Pages, so pdfminer looks for pages among every object the table names,
    behind an /Index that declares `entries` more objects."""
    catalog = {1: b"<< /Type /Catalog >>"}
    return xref_stream_pdf(PAGES | catalog, {}, b"/Index [0 7 100 %d]" % entries)


def test_the_entries_walked_to_find_pages_are_priced_first(charged: list[int]) -> None:
    # 24 million free entries need no lookup, and took 12 s to walk.
    entries = MAX_PRICED_NANOSECONDS // pdf_module._ENTRY_NS
    last = refused_at_the_price_limit(pageless_pdf(entries), charged)
    assert last == pdf_module._ENTRY_NS * (entries + 7)
    assert parse_pdf(pageless_pdf(0)).page_count == 1


def test_priced_work_spent_where_pdfplumber_drops_the_error_still_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # pdfplumber drops any error it meets while it reads the metadata. Later charges would raise
    # again, but a file need not make one, so the read checks the count when it ends.
    spent = pdf_module._Work(nanoseconds=MAX_PRICED_NANOSECONDS + 1)
    monkeypatch.setattr(pdf_module, "_Work", lambda: spent)
    monkeypatch.setattr(pdf_module, "_charge", lambda nanoseconds: None)
    with pytest.raises(ParseError) as exc:
        parse_pdf(xref_stream_pdf(PAGES, {}))
    assert exc.value.code == ErrorCode.TOO_MUCH_TEXT


def test_the_priced_steps_stand_in_for_the_ones_in_the_pinned_pdfminer() -> None:
    # Each relies on pdfminer.six 20260107 calling it from these places. Check them again before
    # moving the pin.
    assert pdfminer.__version__ == "20260107"
    assert pdffont.CMapParser is pdf_module._PricedCMapParser
    assert pdffont.TrueTypeFont is pdf_module._PricedTrueTypeFont
    assert "TrueTypeFont" in pdffont.PDFCIDFont.__init__.__code__.co_names
    parsers = {f"parse_cmap_format_{number}" for number in (0, 2, 4, 6, 10, 12)}
    assert parsers <= set(pdf_module.TrueTypeFont.create_unicode_map.__code__.co_names)
    assert pdffont.Type1FontHeaderParser is pdf_module._PricedType1Parser
    assert "Type1FontHeaderParser" in pdffont.PDFType1Font.__init__.__code__.co_names
    assert {"get_widths", "get_widths2"} <= set(pdffont.PDFCIDFont.__init__.__code__.co_names)
    assert "get_font" in pdf_module._build_font.__code__.co_names  # a Type 0 font builds its child
    for font in (pdffont.PDFSimpleFont, pdffont.PDFCIDFont):
        assert "CMapParser" in font.__init__.__code__.co_names
    assert pdfdocument.PDFStreamParser is pdf_module._PricedStreamParser
    for method in (pdfdocument.PDFDocument._get_objects, pdfdocument.PDFXRefFallback.load):
        assert "PDFStreamParser" in method.__code__.co_names
    assert pdfinterp.PDFResourceManager.get_font is pdf_module._get_font
    assert "_cached_fonts" in pdf_module._build_font.__code__.co_names
    assert pdfinterp.PDFPageInterpreter.init_resources is pdf_module._init_resources


# parse_pdf: glyphs counted as the interpreter draws them (5-B3)


def showing(text: bytes, pages: int = 1) -> bytes:
    """pages pages that each show text with one Tj, from one shared content stream."""
    return drawing_pdf(b"BT /F1 1 Tf 72 720 Td (%s) Tj ET\n" % text, pages=pages)


@pytest.mark.parametrize(
    ("limit", "text", "count"),
    [
        ("MAX_TEXT_CHARS", b"abcd", 4),
        ("MAX_TEXT_CHARS", b"abcd ef", 7),  # the space is in the text, not in the glyph count
        ("MAX_GLYPHS", b"ab  cd", 6),  # a space is a glyph
        ("MAX_PAGE_GLYPHS", b"ab  cd", 6),
    ],
    ids=["text", "text_with_a_space", "glyphs", "page_glyphs"],
)
def test_each_text_and_glyph_limit_passes_exactly_at_its_count(
    limit: str, text: bytes, count: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pdf_module, limit, count)
    assert parse_pdf(showing(text)).page_count == 1
    monkeypatch.setattr(pdf_module, limit, count - 1)
    with pytest.raises(ParseError) as exc:
        parse_pdf(showing(text))
    assert exc.value.code == ErrorCode.TOO_MUCH_TEXT


@pytest.mark.parametrize("limit", ["MAX_TEXT_CHARS", "MAX_GLYPHS", "MAX_PAGE_GLYPHS"])
def test_drawing_stops_at_the_first_glyph_past_a_limit(
    limit: str, work: list[pdf_module._Work], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pdf_module, limit, 10)
    with pytest.raises(ParseError) as exc:
        parse_pdf(showing(b"x" * 1000))
    assert exc.value.code == ErrorCode.TOO_MUCH_TEXT
    assert (work[-1].glyphs, work[-1].characters) == (11, 11)


def test_the_page_limit_counts_each_page_on_its_own(
    work: list[pdf_module._Work], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pdf_module, "MAX_PAGE_GLYPHS", 4)
    assert parse_pdf(showing(b"abcd", pages=3)).page_count == 3
    assert work[-1].glyphs == 12


def test_a_glyph_counts_the_code_points_of_its_text_that_are_not_spaces(
    work: list[pdf_module._Work],
) -> None:
    cmap = b"begincmap 1 beginbfchar <41> <007800200079> endbfchar endcmap"
    content = pdf_stream(b"BT /F1 12 Tf 72 720 Td (A) Tj ET")
    assert parse_pdf(mapped_pdf(cmap, content=content)).source_text == "x y"
    assert (work[-1].glyphs, work[-1].characters) == (1, 2)


def test_the_characters_counted_never_pass_the_length_of_the_text(
    fixture_bytes: dict[str, bytes], work: list[pdf_module._Work]
) -> None:
    # The stop at MAX_TEXT_CHARS rests on this: a file that parses draws no more characters than
    # its text holds.
    parsed = 0
    for name, data in fixture_bytes.items():
        if not name.endswith(".pdf"):
            continue
        try:
            doc = parse_pdf(data)
        except ParseError:
            continue
        parsed += 1
        assert 0 < work[-1].characters <= len(doc.source_text), name
    assert parsed > 20


@pytest.mark.parametrize("shown", [b"x", b" "], ids=["text", "spaces"])
def test_a_long_string_in_a_form_drawn_again_stops_at_the_page_limit(
    shown: bytes, work: list[pdf_module._Work]
) -> None:
    # Files Z1 and Z15: each draw is a handful of operators and 5,000 glyphs, so no operator
    # limit sees them. Drawn a little past the limit only, so a run without it stays small.
    content = b"BT /F1 1 Tf 10 400 Td (%s) Tj ET" % (shown * 5000)
    with pytest.raises(ParseError) as exc:
        parse_pdf(drawing_pdf(b"/Fm1 Do " * (MAX_PAGE_GLYPHS // 5000 + 5), form(content)))
    assert exc.value.code == ErrorCode.TOO_MUCH_TEXT
    assert work[-1].glyphs == MAX_PAGE_GLYPHS + 1


def test_the_text_limit_stops_at_the_page_that_passes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each page adds 6 characters that are no spaces and 8 to the text with its space and the
    # break after it. The text passes 14 on page 2, long before the glyph count does.
    read: list[int] = []
    real = pdf_module._page

    def record(page: Page) -> object:
        read.append(page.page_number)
        return real(page)

    monkeypatch.setattr(pdf_module, "_page", record)
    monkeypatch.setattr(pdf_module, "MAX_TEXT_CHARS", 14)
    with pytest.raises(ParseError) as exc:
        parse_pdf(showing(b"abcd ef", pages=5))
    assert exc.value.code == ErrorCode.TOO_MUCH_TEXT
    assert read == [1, 2]


def test_spaces_the_text_does_not_keep_do_not_count_toward_its_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A glyph can map to text that ends in spaces, and the assembler strips them from each line.
    # The stop between pages must not count what the text will not hold.
    cmap = b"begincmap 1 beginbfchar <41> <%s> endbfchar endcmap" % (b"0061" + b"0020" * 8)
    content = pdf_stream(b"BT /F1 12 Tf 72 720 Td (A) Tj 0 -40 Td (A) Tj ET")
    monkeypatch.setattr(pdf_module, "MAX_TEXT_CHARS", 5)
    assert parse_pdf(mapped_pdf(cmap, content=content)).source_text == "a\na"


def test_a_page_is_dropped_once_it_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    read: list[Page] = []
    held: list[bool] = []
    real = pdf_module._page

    def record(page: Page) -> object:
        held.append(any(hasattr(p, name) for p in read for name in ("_layout", "_objects")))
        read.append(page)
        return real(page)

    monkeypatch.setattr(pdf_module, "_page", record)
    parse_pdf(showing(b"abcd", pages=3))
    assert held == [False, False, False]


def test_a_stream_run_again_is_priced_by_its_bytes(charged: list[int]) -> None:
    # File Z17: an array of numbers draws nothing and counts as one operator, however long.
    content = b"BT /F1 1 Tf [" + b"1 " * 100_000 + b"] TJ ET\n"
    with pytest.raises(ParseError) as exc:
        parse_pdf(drawing_pdf(b"/Fm1 Do " * 12, form(content)))
    assert exc.value.code == ErrorCode.TOO_MUCH_TEXT
    price = pdf_module._REPLAY_NS * len(content)
    assert 0 < charged.count(price) <= MAX_PRICED_NANOSECONDS // price + 1


def test_a_stream_run_once_is_not_priced_by_its_bytes(charged: list[int]) -> None:
    content = b"BT /F1 1 Tf [" + b"1 " * 1000 + b"(x)] TJ ET\n"
    assert parse_pdf(drawing_pdf(content)).source_text == "x"
    assert pdf_module._REPLAY_NS * len(content) not in charged


def test_the_glyph_count_stands_in_for_render_char_of_the_pinned_pdfminer() -> None:
    # pdfplumber's device calls it through super, and pdfminer makes every LTChar in it. Check
    # both again before moving the pin.
    assert pdfminer.__version__ == "20260107"
    assert PDFLayoutAnalyzer.render_char is pdf_module._render_char
    assert PDFPageAggregator.render_char is pdf_module._render_char
    assert "super" in PDFPageAggregatorWithMarkedContent.render_char.__code__.co_names


# parse_pdf: errors (A1)


def test_a_truncated_file_raises_malformed_file_with_no_context_and_only_the_code(
    fixture_bytes: dict[str, bytes],
) -> None:
    with pytest.raises(ParseError) as exc:
        parse_pdf(fixture_bytes["malformed.pdf"])
    assert exc.value.code == ErrorCode.MALFORMED_FILE
    assert str(exc.value) == "MALFORMED_FILE"
    assert exc.value.__suppress_context__


def test_a_password_protected_file_raises_encrypted_pdf(
    fixture_bytes: dict[str, bytes],
) -> None:
    with pytest.raises(ParseError) as exc:
        parse_pdf(fixture_bytes["encrypted.pdf"])
    assert exc.value.code == ErrorCode.ENCRYPTED_PDF
    assert exc.value.__suppress_context__


def test_an_empty_block_from_the_assembler_stays_a_value_error(
    fixture_bytes: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A1 puts ValueError in the PDF catch tuple. The assembler call must sit outside that try,
    # or this caller bug would come back as MALFORMED_FILE.
    real = TextAssembler.add_block
    monkeypatch.setattr(
        TextAssembler, "add_block", lambda self, lines, **kw: real(self, [""], **kw)
    )
    with pytest.raises(ValueError, match="block has no text") as exc:
        parse_pdf(fixture_bytes["simple.pdf"])
    assert not isinstance(exc.value, ParseError)


@pytest.mark.parametrize(
    ("name", "words"),
    [
        ("simple.pdf", ("SERVICES", "Definitions", "Supplier", "Effective", "Schedule")),
        ("partly_scanned.pdf", ("Parties", "Agreement", "parties")),  # an image and a stamp
        ("form_field.pdf", ("Customer", "Acme", "Holdings")),  # a widget with a value
    ],
)
def test_byte_flipped_files_give_a_parse_or_a_parse_error_and_leak_nothing(
    name: str,
    words: tuple[str, ...],
    fixture_bytes: dict[str, bytes],
    caplog: pytest.LogCaptureFixture,
) -> None:
    original = fixture_bytes[name]
    rng = random.Random(20261015)
    caplog.set_level(logging.DEBUG)
    parsed = rejected = 0
    for _ in range(SWEEP_MUTANTS):
        mutant = bytearray(original)
        for _ in range(rng.randint(1, 4)):
            mutant[rng.randrange(len(mutant))] ^= rng.randint(1, 255)
        try:
            doc = parse_pdf(bytes(mutant))
        except ParseError as error:
            rejected += 1
            assert str(error) == error.code.value
            assert error.__context__ is None or error.__suppress_context__
        else:
            parsed += 1
            assert doc.source_text[doc.blocks[0].start : doc.blocks[0].end] == doc.blocks[0].text
    assert parsed and rejected  # the sweep reaches both outcomes
    assert [r for r in caplog.records if r.name.startswith("pdfminer")] == []
    assert not [r for r in caplog.records if any(w in r.getMessage() for w in words)]


def keys(count: int) -> bytes:
    return b" ".join(b"/K%d 0" % n for n in range(count))


def test_the_keys_of_a_forms_resources_are_priced_at_each_draw(
    charged: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 150,000 keys that init_resources only passes over, drawn 2,000 times, took 41 s.
    price = MAX_PRICED_NANOSECONDS // 100 // 1000
    monkeypatch.setattr(pdf_module, "_KEY_NS", price)
    data = drawing_pdf(b"/Fm1 Do " * 200, form(b"n", keys(1000)))
    assert refused_at_the_price_limit(data, charged) == price * 1000


def test_a_font_is_priced_by_its_keys_for_each_build(
    charged: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Inline Type 0 fonts whose descendant held 100,000 keys took 35 s: each build copies them.
    price = MAX_PRICED_NANOSECONDS // 100 // 1000
    monkeypatch.setattr(pdf_module, "_KEY_NS", price)
    font = (
        b"<< /Type /Font /Subtype /Type0 /Encoding /Identity-H /DescendantFonts"
        b" [<< /Type /Font /Subtype /CIDFontType2 /BaseFont /P /CIDSystemInfo"
        b" << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> %s >>] >>" % keys(996)
    )
    data = drawing_pdf(b"/Fm1 Do " * 200, form(b"n", b"/Font << /G %s >>" % font))
    refused_at_the_price_limit(data, charged)
    # 996 keys, the four above them and the /Encoding copied in: under a hundred builds fit.
    assert 90 <= charged.count(price * 1001) <= 100


def shared_list_pdf(entry: str, items: bytes, others: dict[int, bytes] | None = None) -> bytes:
    """100 pages whose entry is one list, object 5. Object 4 is an empty stream."""
    pages = 100
    box = b"" if entry == "MediaBox" else b"/MediaBox [0 0 612 792] "
    page = b"<< /Type /Page /Parent 2 0 R %s/%s 5 0 R >>" % (box, entry.encode())
    kids = b" ".join(b"%d 0 R" % (10 + n) for n in range(pages))
    tree = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, pages)
    objects = {1: PAGES[1], 2: tree, 4: packed(b""), 5: b"[%s]" % items} | (others or {})
    return xref_stream_pdf(objects | {10 + n: page for n in range(pages)}, {})


@pytest.mark.parametrize(
    ("entry", "item"),
    [("MediaBox", b"0 "), ("CropBox", b"0 "), ("Contents", b"4 0 R "), ("Annots", b"null ")],
)
def test_a_list_that_pages_share_is_priced_for_each_page(
    entry: str, item: bytes, charged: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 100 pages naming one /MediaBox of two million numbers, 4 MB, took 60 s.
    price = MAX_PRICED_NANOSECONDS // 100 // 1000
    monkeypatch.setattr(pdf_module, "_ITEM_NS", price)
    data = shared_list_pdf(entry, item * 1000)
    assert refused_at_the_price_limit(data, charged) == price * 1000


class LoopingDoc:
    """The part of a document a reference needs. Fails instead of being followed forever."""

    def __init__(self, targets: dict[int, int]) -> None:
        self.targets, self.reads = targets, 0

    def getobj(self, objid: int) -> object:
        self.reads += 1
        assert self.reads < 100, "followed without end"
        return PDFObjRef(self, self.targets[objid]) if objid in self.targets else "value"


@pytest.mark.parametrize(
    ("targets", "found"),
    [({1: 1}, "gone"), ({1: 2, 2: 1}, "gone"), ({1: 2, 2: 3}, "value")],
    ids=["itself", "a_pair", "a_short_chain"],
)
def test_a_chain_of_references_ends(targets: dict[int, int], found: str) -> None:
    # An object that is a reference to itself, in a file of 479 bytes, ran to the parse kill.
    assert resolve1(PDFObjRef(LoopingDoc(targets), 1), "gone") == found


def doubly_listed(depth: int) -> dict[int, bytes]:
    """Objects from 10 that each list the next twice, so a full walk visits 2**depth lists."""
    return {10 + n: b"[%d 0 R %d 0 R]" % (11 + n, 11 + n) for n in range(depth)} | {
        10 + depth: b"0"
    }


@pytest.mark.parametrize("entry", [b"/CropBox 10 0 R", b"/Rotate 10 0 R"])
def test_a_page_entry_is_read_one_level_deep(entry: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    # 27 levels, 1.6 KB, ran the parse child into its memory cap.
    reads: list[int] = []
    real = pdfdocument.PDFDocument.getobj
    monkeypatch.setattr(
        pdfdocument.PDFDocument, "getobj", lambda doc, n: reads.append(n) or real(doc, n)
    )
    page = PAGES[3].replace(b"/Parent 2 0 R", b"/Parent 2 0 R " + entry)
    with pytest.raises(ParseError):
        parse_pdf(xref_stream_pdf(PAGES | {3: page} | doubly_listed(12), {}))
    assert len(reads) < 200


def test_no_list_the_file_sizes_is_walked_for_each_object(monkeypatch: pytest.MonkeyPatch) -> None:
    # An image's colour space of 100,000 entries drawn 2,000 times ran into the memory cap, and
    # a marked-content id that is a list was copied for every glyph inside it.
    walked: list[int] = []
    real = plumber_page.resolve_all
    monkeypatch.setattr(
        plumber_page,
        "resolve_all",
        lambda v: walked.append(len(v) if isinstance(v, list | tuple | dict) else 0) or real(v),
    )
    entries = b"/Type /XObject /Subtype /Image /Width 1 /Height 1 /BitsPerComponent 8"
    image = packed(b"\x00", entries + b" /ColorSpace [%s]" % (b"0 " * 100))
    content = b"/P <</MCID [%s]>> BDC BT /F1 12 Tf 72 720 Td (ok) Tj ET /Fm1 Do EMC"
    assert parse_pdf(drawing_pdf(content % (b"0 " * 100), image)).page_count == 1
    assert walked and max(walked) <= 6  # a matrix


def test_the_document_information_is_not_decoded() -> None:
    # 1,000 keys naming one string of 1 MB took 75 s and 1 GiB. Nothing here reads them.
    data = xref_stream_pdf(PAGES, {}, b"/Info << /Title (abc) >>")
    assert pdfplumber.open(io.BytesIO(data)).metadata == {"Title": b"abc"}


def test_resources_that_forms_share_are_walked_once(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1,000 forms over one dictionary of 20,000 XObjects took 11 s before any page was read.
    entries = b" ".join(b"/X%d %d 0 R" % (n, 20 + n % 20) for n in range(100))
    drawn = packed(b"n", b"/Type /XObject /Subtype /Form /BBox [0 0 1 1] /Resources 5 0 R")
    page = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources 5 0 R >>"
    objects = {1: PAGES[1], 2: PAGES[2], 3: page, 5: b"<< /XObject << %s >> >>" % entries}
    data = xref_stream_pdf(objects | {20 + n: drawn for n in range(20)}, {})
    doc = pdfdocument.PDFDocument(PDFParser(io.BytesIO(data)))
    [source] = PDFPage.create_pages(doc)
    reads: list[object] = []
    monkeypatch.setattr(pdf_module, "resolve1", lambda x: reads.append(x) or resolve1(x))
    assert len(list(pdf_module._content_streams(source, set()))) == 20
    assert len(reads) < 400


def test_a_blank_value_that_annotations_share_is_read_once() -> None:
    # 2,000 widgets naming one value of 4 MB of blanks scanned it 2,000 times.
    class Blank(bytes):
        reads = 0

        def strip(self, chars: object = None) -> bytes:
            Blank.reads += 1
            return b""

    annot = {"Subtype": LIT("Widget"), "V": Blank()}
    blank: set[int] = set()
    assert not pdf_module._has_annotation_text([annot] * 3, blank)
    assert not pdf_module._has_annotation_text([annot], blank)
    assert Blank.reads == 1


def aes_pdf(u: bytes) -> bytes:
    """An AES-256 (revision 6) file with this /U string, which a real one keeps to 48 bytes."""
    entry = (
        b"<< /Filter /Standard /V 5 /R 6 /Length 256 /P -4 /CF << /StdCF << /CFM /AESV3 >> >>"
        b" /StmF /StdCF /StrF /StdCF /O (%s) /U (%s) /OE (%s) /UE (%s) >>"
    ) % (b"o" * 48, u, b"e" * 32, b"e" * 32)
    return xref_stream_pdf(PAGES | {9: entry}, {}, b"/Encrypt 9 0 R /ID [(0123) (0123)]")


def test_the_password_check_hashes_48_bytes_of_the_u_string(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each of at least 64 rounds hashes 64 copies of it: 1 MB took 11 s.
    lengths: list[int] = []
    handler = pdfdocument.PDFStandardSecurityHandlerV5
    real = handler._r6_password
    monkeypatch.setattr(
        handler,
        "_r6_password",
        lambda self, password, salt, vector=None: (
            lengths.append(len(vector or b"")) or real(self, password, salt, vector)
        ),
    )
    with pytest.raises(ParseError) as exc:
        parse_pdf(aes_pdf(b"u" * 1000))
    assert exc.value.code == ErrorCode.ENCRYPTED_PDF
    assert max(lengths) == 48


def test_a_range_that_copies_a_long_destination_stops_at_the_decode_budget(
    spent: list[int],
) -> None:
    # 65,536 codes over one destination of 200,000 bytes, 1.2 KB, ran into the memory cap.
    destination = b"0041" * 100_000
    cmap = b"begincmap 1 beginbfrange <0000> <FFFF> <%s> endbfrange endcmap" % destination
    assert refused_at_the_budget(mapped_pdf(cmap), spent) == 65536 * (len(destination) // 2 - 8)


def test_zeds_past_the_content_budget_are_counted_without_decoding_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 9.9 MB of them built 40 MB in pieces and peaked at 947 MiB before the budget saw it.
    decoded: list[int] = []
    monkeypatch.setattr(pdf_module, "ascii85decode", lambda data: decoded.append(len(data)))
    stream = PDFStream({"Filter": LIT("ASCII85Decode")}, b"z" * 1001)
    assert pdf_module._decoded_length(stream, 4000) == 4001
    assert not decoded
