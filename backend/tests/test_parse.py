from __future__ import annotations

import random

import pytest

import app.parsing as parsing
from app.parsing import ErrorCode, ParseError, WarningCode, parse_document
from app.parsing.docx import parse_docx
from app.parsing.errors import MAX_INPUT_BYTES
from app.parsing.pdf import parse_pdf
from tests.fixtures.build import NAMES, Fixtures, build_docx
from tests.test_invariants import assert_valid_nodes

# A paragraph that anchors a VML text box, so the reader raises TEXT_BOX_CONTENT.
_BOX = (
    "<w:p><w:r><w:pict><v:shape><v:textbox><w:txbxContent>"
    "<w:p><w:r><w:t>Boxed.</w:t></w:r></w:p>"
    "</w:txbxContent></v:textbox></v:shape></w:pict></w:r></w:p>"
)


def paragraph(text: str) -> str:
    return f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def test_only_the_entry_point_the_models_and_the_code_lists_are_public() -> None:
    assert set(parsing.__all__) == {
        "ErrorCode",
        "ParseError",
        "ParsedDocument",
        "WarningCode",
        "parse_document",
    }


@pytest.mark.parametrize("name", NAMES)
def test_every_fixture_parses_or_raises_its_registered_code(name: str, fixtures: Fixtures) -> None:
    path, expected = fixtures[name]
    data = path.read_bytes()
    if expected is not None:
        with pytest.raises(ParseError) as exc:
            parse_document(data)
        assert exc.value.code == expected
        return
    doc = parse_document(data)
    direct = (parse_docx if name.endswith(".docx") else parse_pdf)(data)
    assert doc.source_text == direct.source_text
    assert doc.blocks == direct.blocks
    assert_valid_nodes(doc, doc.nodes)


def test_the_structure_tree_is_attached_to_the_parsed_document(fixtures: Fixtures) -> None:
    doc = parse_document(fixtures["simple.docx"][0].read_bytes())
    assert [(n.kind, n.label) for n in doc.nodes] == [
        ("heading", None),
        ("section", "1"),
        ("clause", "1.1"),
        ("subclause", "(a)"),
        ("definition", "Services"),
        ("section", "2"),
        ("clause", "2.1"),
    ]


def test_reader_warnings_come_first_and_structure_warnings_follow() -> None:
    # (i) to (v) after (a) to (u) continue both the letters and a numeral run, which is the
    # structure builder's ambiguity warning.
    letters = "".join(paragraph(f"({c}) Item.") for c in "abcdefghijklmnopqrstu")
    numerals = "".join(paragraph(f"({n}) Item.") for n in ("i", "ii", "iii", "iv", "v"))
    doc = parse_document(build_docx(_BOX + paragraph("1.1 Intro.") + letters + numerals))
    assert [w.code for w in doc.warnings] == [
        WarningCode.TEXT_BOX_CONTENT,
        WarningCode.NUMBERING_AMBIGUOUS,
    ]


def test_empty_input_is_rejected() -> None:
    with pytest.raises(ParseError) as exc:
        parse_document(b"")
    assert exc.value.code == ErrorCode.EMPTY_FILE


def test_input_over_the_size_limit_is_rejected_before_its_type_is_read() -> None:
    with pytest.raises(ParseError) as exc:
        parse_document(b"%PDF-" + bytes(MAX_INPUT_BYTES))
    assert exc.value.code == ErrorCode.FILE_TOO_LARGE


def test_input_of_exactly_the_size_limit_is_read() -> None:
    with pytest.raises(ParseError) as exc:
        parse_document(b"PK\x03\x04" + bytes(MAX_INPUT_BYTES - 4))
    assert exc.value.code == ErrorCode.MALFORMED_FILE


@pytest.mark.parametrize(
    "prefix",
    [b"\n", b"\xef\xbb\xbf", b"x" * 100, b"x" * 1019],
    ids=["newline", "bom", "100_bytes", "1019_bytes"],
)
def test_a_pdf_with_bytes_before_the_header_reads_like_the_plain_file(
    prefix: bytes, fixture_bytes: dict[str, bytes]
) -> None:
    # The offsets in a PDF count from its header. This file, with its xref stream, only reads
    # when the bytes in front are cut off first.
    plain = fixture_bytes["xref_stream.pdf"]
    assert parse_document(prefix + plain) == parse_document(plain)


def test_a_file_that_is_neither_pdf_nor_docx_is_unsupported() -> None:
    with pytest.raises(ParseError) as exc:
        parse_document(b"plain text, not a document")
    assert exc.value.code == ErrorCode.UNSUPPORTED_TYPE


@pytest.mark.parametrize("name", ["simple.pdf", "simple.docx"])
def test_a_damaged_file_parses_or_raises_a_parse_error(
    name: str, fixture_bytes: dict[str, bytes]
) -> None:
    """500 seeded copies, damaged in turn the three ways the 27 November probe used: up to 40
    bytes overwritten, the end cut off, or up to 2,000 random bytes inserted. The sweeps in
    test_pdf.py and test_docx.py call the readers. This one goes through the type check too,
    where 5-A1's zipfile errors escaped as a 500. A zip member's checksum stops most damage, so
    few DOCX copies get past the archive (the XML sweep is test_docx.py's)."""
    rng = random.Random(20261127)
    escaped = []
    for index in range(500):
        mutant = bytearray(fixture_bytes[name])
        if index % 3 == 0:
            for _ in range(rng.randint(1, 40)):
                mutant[rng.randrange(len(mutant))] = rng.randrange(256)
        elif index % 3 == 1:
            del mutant[rng.randrange(1, len(mutant)) :]
        else:
            at = rng.randrange(len(mutant))
            mutant[at:at] = rng.randbytes(rng.randint(1, 2000))
        try:
            parse_document(bytes(mutant))
        except ParseError:
            pass
        except Exception as error:
            escaped.append((index, type(error).__name__))
    assert escaped == []
