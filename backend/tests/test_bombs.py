"""5-B5. Every bomb class that 5-B met, built small, in one test.

Each file goes through the real parse child first, under the memory cap and a hang guard, so a
limit that stops working fails here without filling the machine. Then this process parses it
again and checks where its limit stopped it. A case that lowers a limit, to keep its file small,
runs in this process only."""

from __future__ import annotations

import io
import json
import struct
import subprocess
import sys
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial

import pytest

from app.config import PARSE_MEMORY_MIB
from app.parsing import docx as docx_module
from app.parsing import parse_document
from app.parsing import pdf as pdf_module
from app.parsing.errors import (
    MAX_ARCHIVE_BYTES,
    MAX_DECODED_BYTES,
    MAX_DECODED_CONTENT_BYTES,
    MAX_DOCX_MEMBERS,
    MAX_DOCX_XML_BYTES,
    MAX_PAGE_OPERATORS,
    MAX_PRICED_NANOSECONDS,
    ErrorCode,
    ParseError,
)
from app.services.memcap import CappedProcess
from tests.fixtures.build import _docx_files, _raw_pdf, build_docx, related_part
from tests.test_pdf import (
    A85_BOMB,
    FONT,
    FONT_LISTS,
    LZW_BOMB,
    PADDED_ROWS,
    PAGES,
    TRUETYPE_CMAPS,
    aes_pdf,
    bfchar,
    bomb_pdf,
    bomb_stream,
    cid_pdf,
    doubly_listed,
    drawing_pdf,
    form,
    glyphs,
    index_pdf,
    keys,
    listed_pdf,
    looping_pdf,
    lzw_codes,
    mapped_pdf,
    nested_pdf,
    packed,
    pageless_pdf,
    pdf_stream,
    repeated_section_pdf,
    runaway_info_pdf,
    runaway_pdf,
    shared_list_pdf,
    showing,
    truetype_pdf,
    truetype_program_pdf,
    type1_pdf,
    wide_tree_pdf,
    xref_stream_pdf,
)

MIB = 1024 * 1024
HANG_GUARD = 30  # seconds for the child
PEAK_MIB = 512  # VmPeak of the child (Linux only): a third of the cap, as it varies by machine


@dataclass
class Seen:
    """What one parse in this process spent, in the order it spent it."""

    content: list[int] = field(default_factory=list)  # bytes of each page content stream (A11)
    decoded: list[int] = field(default_factory=list)  # bytes taken from the decode budget
    priced: list[int] = field(default_factory=list)  # nanoseconds taken from the priced work
    work: list[pdf_module._Work] = field(default_factory=list)  # the interpreter's counts
    unpacked: int = 0  # bytes read out of a DOCX package
    opened: int = 0  # packages handed to the DOCX library
    parts: int = 0  # XML parts the DOCX reader asked the root of


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> Seen:
    log = Seen()
    length, spend, charge = pdf_module._decoded_length, pdf_module._spend, pdf_module._charge
    make_work, root, document = pdf_module._Work, docx_module._root, docx_module.Document
    read = zipfile.ZipExtFile.read

    def measure(stream: object, limit: int) -> int:
        log.content.append(length(stream, limit))
        return log.content[-1]

    def take(size: int) -> None:
        log.decoded.append(size)
        spend(size)

    def price(nanoseconds: int) -> None:
        log.priced.append(nanoseconds)
        charge(nanoseconds)

    def count() -> pdf_module._Work:
        log.work.append(make_work())
        return log.work[-1]

    def unpack(self: zipfile.ZipExtFile, n: int = -1) -> bytes:
        chunk = read(self, n)
        log.unpacked += len(chunk)
        return chunk

    def open_package(package: object) -> object:
        log.opened += 1
        return document(package)

    def find_root(part: object) -> object:
        log.parts += 1
        return root(part)

    monkeypatch.setattr(pdf_module, "_decoded_length", measure)
    monkeypatch.setattr(pdf_module, "_spend", take)
    monkeypatch.setattr(pdf_module, "_charge", price)
    monkeypatch.setattr(pdf_module, "_Work", count)
    monkeypatch.setattr(zipfile.ZipExtFile, "read", unpack)
    monkeypatch.setattr(docx_module, "Document", open_package)
    monkeypatch.setattr(docx_module, "_root", find_root)
    return log


# Where a parse stopped. Each limit check holds only if the last amount is the one that crossed.


def at_the_content_budget(seen: Seen) -> None:
    assert sum(seen.content[:-1]) <= MAX_DECODED_CONTENT_BYTES < sum(seen.content)


def at_the_decode_budget(seen: Seen) -> None:
    assert sum(seen.decoded[:-1]) <= MAX_DECODED_BYTES < sum(seen.decoded)


def at_the_price_limit(seen: Seen) -> None:
    assert sum(seen.priced[:-1]) <= MAX_PRICED_NANOSECONDS < sum(seen.priced)


def one_past(limit: str, count: Callable[[pdf_module._Work], int]) -> Callable[[Seen], None]:
    def check(seen: Seen) -> None:
        assert count(seen.work[-1]) == getattr(pdf_module, limit) + 1

    return check


AT_PAGE_OPERATORS = one_past("MAX_PAGE_OPERATORS", lambda w: w.operators - w.page_start)
AT_OPERATORS = one_past("MAX_OPERATORS", lambda w: w.operators)
AT_REPLAYED = one_past("MAX_REPLAYED_OPERATORS", lambda w: w.replayed)
AT_DRAWS = one_past("MAX_DRAWS", lambda w: w.draws)
AT_PAGE_GLYPHS = one_past("MAX_PAGE_GLYPHS", lambda w: w.glyphs - w.page_glyph_start)
AT_GLYPHS = one_past("MAX_GLYPHS", lambda w: w.glyphs)
AT_TEXT = one_past("MAX_TEXT_CHARS", lambda w: w.characters)


def inside_every_budget(seen: Seen) -> None:
    assert sum(seen.decoded) <= MAX_DECODED_BYTES
    assert sum(seen.priced) <= MAX_PRICED_NANOSECONDS


def next_to_nothing_decoded(seen: Seen) -> None:
    assert sum(seen.decoded) < MIB


def before_any_content_ran(seen: Seen) -> None:
    assert seen.work[-1].operators == 0


def after_a_few_runaway_reads(seen: Seen) -> None:
    assert seen.work[-1].parsed < 200_000  # 100 reads of the 40 KB filler would be 4 MB


def unopened(limit: int) -> Callable[[Seen], None]:
    def check(seen: Seen) -> None:
        assert seen.opened == 0
        assert seen.unpacked <= limit + docx_module._READ_STEP

    return check


def before_any_member_was_read(seen: Seen) -> None:
    assert seen.opened == 0 and seen.unpacked == 0


def by_the_xml_reader(seen: Seen) -> None:
    assert seen.opened == 1


def with_each_part_read_once(seen: Seen) -> None:
    assert 0 < seen.parts < 10


# The files. Letters are those of the 27 November probe and of the 5-B tables in BuildLog.md.


def content(data: bytes, entries: bytes) -> bytes:
    return xref_stream_pdf(PAGES | {4: pdf_stream(data, entries)}, {})


def unicode_map(data: bytes, entries: bytes) -> bytes:
    """data as the ToUnicode map of the page's font, which the content budget never reads."""
    font = FONT[:-2] + b"/ToUnicode 6 0 R >>"
    return xref_stream_pdf(PAGES | {5: font, 6: pdf_stream(data, entries)}, {})


def half_a_flate_stream() -> bytes:
    whole = zlib.compress(b" " * 4_000_000, 9)
    return content(whole[: len(whole) // 2], b"/Filter /FlateDecode")


def dense_object_stream() -> bytes:
    head = b"2 0 3 %d " % (len(PAGES[2]) + 1)
    padding = b"0 " * (MAX_PRICED_NANOSECONDS // pdf_module._OBJSTM_NS // 2 + 1)
    data = head + PAGES[2] + b" " + PAGES[3] + b" " + padding
    objstm = packed(data, b"/Type /ObjStm /N 2 /First %d" % len(head))
    return xref_stream_pdf({n: PAGES[n] for n in (1, 4, 5)} | {6: objstm}, {2: (6, 0), 3: (6, 1)})


def image_bomb() -> bytes:
    image = packed(
        bytes(64 * MIB),
        b"/Type /XObject /Subtype /Image /Width 8192 /Height 8192 /ColorSpace /DeviceGray"
        b" /BitsPerComponent 8",
    )
    return drawing_pdf(b"BT /F1 12 Tf 72 720 Td (x) Tj ET q 100 0 0 100 72 72 cm /Fm1 Do Q", image)


def redrawn(resources: bytes) -> bytes:
    """A form of one operator with these resources, drawn 1,000 times."""
    return drawing_pdf(b"/Fm1 Do " * 1000, form(b"n", resources))


def chained_sections() -> bytes:
    """200 cross-reference sections chained by /Prev behind a page tree of 20,000 missing
    objects, so each lookup asks all 201 tables."""
    kids = b"".join(b"%d 0 R " % n for n in range(1000, 21_000))
    pages = b"<< /Type /Pages /Kids [3 0 R %s] /Count 1 >>" % kids
    base = xref_stream_pdf(PAGES | {2: pages}, {})
    out, previous = bytearray(base), base.index(b"6 0 obj")
    for _ in range(200):
        at = len(out)
        out += b"xref\n0 0\ntrailer\n<< /Size 1 /Prev %d >>\n" % previous
        previous = at
    return bytes(out + b"startxref\n%d\n%%%%EOF\n" % previous)


def many_tables() -> bytes:
    """A TrueType program of 65,535 table records, read again by each of 20 fonts."""
    program = b"\x00\x01\x00\x00" + struct.pack(">HHHH", 65535, 16, 0, 0)
    program += struct.pack(">4sLLL", b"zzzz", 0, 0, 0) * 65535
    return truetype_program_pdf(program, fonts=20)


def empty_segments() -> bytes:
    """2,000 cmap subtables that share one format 4 table of 32,000 segments that map nothing."""
    segments = 32_000
    subtable = struct.pack(">HHHHHHH", 4, 0, 0, segments * 2, 0, 0, 0)
    subtable += struct.pack(f">{segments}H", *[0] * segments) + bytes(2)
    subtable += struct.pack(f">{segments}H", *[1] * segments) + bytes(segments * 4)
    count = 2000
    records = struct.pack(">HHL", 0, 3, 4 + 8 * count) * count
    table = struct.pack(">HH", 0, count) + records + subtable
    program = b"\x00\x01\x00\x00" + struct.pack(">HHHH", 1, 16, 0, 0)
    program += struct.pack(">4sLLL", b"cmap", 0, 28, len(table))
    return truetype_program_pdf(program + table)


def string_in_a_form(glyph: bytes) -> bytes:
    shown = b"BT /F1 1 Tf 10 400 Td (%s) Tj ET" % (glyph * 5000)
    return drawing_pdf(b"/Fm1 Do " * 25, form(shown))


def expanding(filler: bytes, mib: int) -> bytes:
    """A good package plus one member of mib MiB of filler."""
    buffer = io.BytesIO(build_docx("<w:p><w:r><w:t>x</w:t></w:r></w:p>"))
    with zipfile.ZipFile(buffer, "a", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/media/big.bin", filler * (mib * MIB))
    return buffer.getvalue()


def entities(declarations: str, name: str) -> bytes:
    return build_docx(
        f"<w:p><w:r><w:t>&{name};</w:t></w:r></w:p>", prolog=f"<!DOCTYPE d [{declarations}]>"
    )


def laughs() -> bytes:
    nested = "".join(f'<!ENTITY a{n} "{f"&a{n - 1};" * 10}">' for n in range(1, 10))
    return entities('<!ENTITY a0 "ha">' + nested, "a9")


def many_note_relationships() -> bytes:
    """2,000 relationships that all name one footnotes part."""
    notes = related_part("footnotes", "<w:x/>" * 1000)
    files = _docx_files("<w:p><w:r><w:t>x</w:t></w:r></w:p>", [notes])
    rels = files["word/_rels/document.xml.rels"]
    entry = rels[rels.index("<Relationship Id=") : rels.index("</Relationships>")]
    more = "".join(entry.replace('Id="rId1"', f'Id="rId{n}"') for n in range(2, 2002))
    files["word/_rels/document.xml.rels"] = rels.replace(
        "</Relationships>", more + "</Relationships>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in files.items():
            archive.writestr(name, body)
    return buffer.getvalue()


@dataclass(frozen=True)
class Case:
    build: Callable[[], bytes]
    code: ErrorCode | None  # None: the file parses
    stopped: Callable[[Seen], None]
    lowered: tuple[tuple[str, int], ...] = ()  # limits of pdf.py, set in this process only


TOO_MUCH = ErrorCode.TOO_MUCH_TEXT
NO_TEXT = ErrorCode.NO_TEXT_FOUND
MALFORMED = ErrorCode.MALFORMED_FILE


def keyed_font() -> bytes:
    """A Type 0 font given directly in a form, so each of 2,000 draws copies its descendant."""
    font = (
        b"<< /Type /Font /Subtype /Type0 /Encoding /Identity-H /DescendantFonts"
        b" [<< /Type /Font /Subtype /CIDFontType2 /BaseFont /P %s >>] >>" % keys(20_000)
    )
    return drawing_pdf(b"/Fm1 Do " * 2000, form(b"n", b"/Font << /G %s >>" % font))


def self_reference() -> bytes:
    """A page whose content is an object that is a reference to itself."""
    page = PAGES[3].replace(b"/Contents 4 0 R", b"/Contents 6 0 R")
    return xref_stream_pdf(PAGES | {3: page, 6: b"6 0 R"}, {})


def doubled_box() -> bytes:
    page = PAGES[3].replace(b"/Parent 2 0 R", b"/Parent 2 0 R /CropBox 10 0 R")
    return xref_stream_pdf(PAGES | {3: page} | doubly_listed(27), {})


def coloured_image() -> bytes:
    """An image whose colour space is a list of 100,000 entries, drawn 2,000 times."""
    entries = b"/Type /XObject /Subtype /Image /Width 1 /Height 1 /BitsPerComponent 8"
    entries += b" /ColorSpace [%s]" % (b"0 " * 100_000)
    return drawing_pdf(b"/Fm1 Do " * 2000, packed(b"\x00", entries))


def listed_mcid() -> bytes:
    """3,000 glyphs inside a marked-content id that is a list of 100,000 entries."""
    text = b"/P <</MCID [%s]>> BDC BT /F1 12 Tf 72 720 Td (%s) Tj ET EMC"
    return xref_stream_pdf(PAGES | {4: packed(text % (b"0 " * 100_000, b"a" * 3000)), 5: FONT}, {})


def shared_title() -> bytes:
    """1,000 information keys that name one string of 1 MB."""
    info = b" ".join(b"/K%d 6 0 R" % n for n in range(1000))
    objects = PAGES | {6: b"(%s)" % (b"a" * 1_000_000), 7: b"<< %s >>" % info}
    return xref_stream_pdf(objects, {}, b"/Info 7 0 R")


def shared_resources() -> bytes:
    """1,000 forms over one dictionary that names them 100,000 times."""
    entries = b" ".join(b"/X%d %d 0 R" % (n, 20 + n % 1000) for n in range(100_000))
    drawn = packed(b"n", b"/Type /XObject /Subtype /Form /BBox [0 0 1 1] /Resources 5 0 R")
    page = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources 5 0 R >>"
    objects = {1: PAGES[1], 2: PAGES[2], 3: page, 5: b"<< /XObject << %s >> >>" % entries}
    return xref_stream_pdf(objects | {20 + n: drawn for n in range(1000)}, {})


def shared_blanks() -> bytes:
    """100 pages of 2,000 widgets each, all naming one value of 1 MB of blanks."""
    others = {
        6: b"(%s)" % (b" " * 1_000_000),
        7: b"<< /Type /Annot /Subtype /Widget /V 6 0 R >>",
    }
    return shared_list_pdf("Annots", b"7 0 R " * 2000, others)


CASES = {
    # decoded bytes
    "A_content_stream": Case(
        lambda: drawing_pdf(b" " * (64 * MIB)), TOO_MUCH, at_the_content_budget
    ),
    **{
        name: Case(
            lambda kind=kind: bomb_pdf(kind, bomb_stream(64 * MIB)), TOO_MUCH, at_the_decode_budget
        )
        for name, kind in (
            ("B_object_stream", "object_stream"),
            ("C_to_unicode", "to_unicode"),
            ("D_font_file", "font_file"),
            ("metadata", "info"),
        )
    },
    "P_lzw": Case(lambda: content(LZW_BOMB, b"/Filter /LZWDecode"), TOO_MUCH, at_the_decode_budget),
    "Q_runlength": Case(
        lambda: content(b"\x81 " * 250_000, b"/Filter /RunLengthDecode"),
        TOO_MUCH,
        at_the_decode_budget,
    ),
    "R_flate_cut_short": Case(half_a_flate_stream, NO_TEXT, inside_every_budget),
    "S_fax": Case(
        lambda: content(
            b"\xff" * 200, b"/Filter /CCITTFaxDecode /DecodeParms << /K -1 /Columns 10000 >>"
        ),
        NO_TEXT,
        inside_every_budget,
    ),
    "T_lzw_clear_codes": Case(
        lambda: content(lzw_codes(*[256] * 50_000), b"/Filter /LZWDecode"),
        NO_TEXT,
        inside_every_budget,
    ),
    "U_lzw_one_byte_codes": Case(
        lambda: content(lzw_codes(256, 65, *[66] * 20_000), b"/Filter /LZWDecode"),
        NO_TEXT,
        inside_every_budget,
    ),
    "V_paeth_rows": Case(
        lambda: unicode_map(
            zlib.compress(PADDED_ROWS, 9),
            b"/Filter /FlateDecode /DecodeParms << /Predictor 12 /Columns 1000 >>",
        ),
        TOO_MUCH,
        at_the_decode_budget,
    ),
    "W_png_columns": Case(
        lambda: unicode_map(
            zlib.compress(b"\x00 "),
            b"/Filter /FlateDecode /DecodeParms << /Predictor 12 /Columns 1000000000 >>",
        ),
        TOO_MUCH,
        at_the_decode_budget,
    ),
    "X_ascii85": Case(
        lambda: unicode_map(A85_BOMB, b"/Filter /ASCII85Decode"), TOO_MUCH, at_the_decode_budget
    ),
    # operators and draws
    "N_form_drawn_again": Case(
        lambda: drawing_pdf(b"/Fm1 Do " * 200, form(glyphs(200))), TOO_MUCH, AT_REPLAYED
    ),
    "O_stream_shared_by_pages": Case(
        lambda: drawing_pdf(glyphs(1000), pages=100), TOO_MUCH, AT_REPLAYED
    ),
    "I_dense_shared_pages": Case(
        lambda: drawing_pdf(glyphs(MAX_PAGE_OPERATORS // 2), pages=100),
        TOO_MUCH,
        AT_PAGE_OPERATORS,
    ),
    "Z2_empty_form": Case(lambda: drawing_pdf(b"/Fm1 Do " * 4000, form(b"")), TOO_MUCH, AT_DRAWS),
    "Z3_image_drawn_again": Case(lambda: drawing_pdf(b"/Fm1 Do " * 4000), TOO_MUCH, AT_DRAWS),
    "Z8_unique_operators": Case(lambda: drawing_pdf(b"n " * 60_000), TOO_MUCH, AT_PAGE_OPERATORS),
    "Z14_operator_backstop": Case(
        lambda: drawing_pdf(b"n " * 1200), TOO_MUCH, AT_OPERATORS, (("MAX_OPERATORS", 1000),)
    ),
    "H_form_draws_itself": Case(
        lambda: drawing_pdf(
            b"BT /F1 12 Tf 72 720 Td (Loop ends) Tj ET /Fm1 Do",
            form(b"/Fm1 Do", b"/XObject << /Fm1 6 0 R >>"),
        ),
        None,
        inside_every_budget,
    ),
    "Z9_inline_image_false_ends": Case(
        lambda: drawing_pdf(b"BI /W 1 /H 1 /CS /G /BPC 8 ID " + b"E" * MIB + b" EI"),
        NO_TEXT,
        inside_every_budget,
    ),
    # priced work
    "Z4_direct_fonts": Case(
        lambda: redrawn(b"/Font << %s >>" % b" ".join(b"/G%d %s" % (n, FONT) for n in range(100))),
        TOO_MUCH,
        at_the_price_limit,
    ),
    "Z5_one_map_many_fonts": Case(
        lambda: mapped_pdf(bfchar(5000), fonts=1000), TOO_MUCH, at_the_price_limit
    ),
    "Z6_dense_map": Case(lambda: mapped_pdf(bfchar(50_000)), TOO_MUCH, at_the_price_limit),
    "Z7_dense_object_stream": Case(dense_object_stream, TOO_MUCH, at_the_price_limit),
    "Z10_map_range": Case(
        lambda: mapped_pdf(
            b"begincmap 1 beginbfrange <00000000> <FFFFFFFF> <0041> endbfrange endcmap"
        ),
        TOO_MUCH,
        at_the_price_limit,
    ),
    "Z11_colour_spaces": Case(
        lambda: redrawn(
            b"/ColorSpace << %s >>" % b" ".join(b"/C%d /DeviceRGB" % n for n in range(10_000))
        ),
        TOO_MUCH,
        at_the_price_limit,
    ),
    "Z12_xobject_names": Case(
        lambda: redrawn(b"/XObject << %s >>" % b" ".join(b"/X%d 5 0 R" % n for n in range(10_000))),
        TOO_MUCH,
        at_the_price_limit,
    ),
    "Z17_numbers_drawn_again": Case(
        lambda: drawing_pdf(
            b"/Fm1 Do " * 12, form(b"BT /F1 1 Tf [" + b"1 " * 100_000 + b"] TJ ET\n")
        ),
        TOO_MUCH,
        at_the_price_limit,
    ),
    "empty_streams_listed": Case(
        lambda: drawing_pdf(b" ", contents=b"[%s]" % (b"4 0 R " * 30_000)),
        TOO_MUCH,
        at_the_price_limit,
    ),
    "width_range": Case(lambda: cid_pdf(b"/W [0 4294967295 1000]"), TOO_MUCH, at_the_price_limit),
    "truetype_group": Case(
        lambda: truetype_pdf(TRUETYPE_CMAPS["format_12"]), TOO_MUCH, at_the_price_limit
    ),
    "type1_program": Case(lambda: type1_pdf(b"[]" * 250_000), TOO_MUCH, at_the_price_limit),
    # glyphs and text
    "Z1_string_in_a_form": Case(lambda: string_in_a_form(b"x"), TOO_MUCH, AT_PAGE_GLYPHS),
    "Z15_spaces_in_a_form": Case(lambda: string_in_a_form(b" "), TOO_MUCH, AT_PAGE_GLYPHS),
    "Z1c_one_long_string": Case(lambda: showing(b"x" * 120_000), TOO_MUCH, AT_PAGE_GLYPHS),
    "G11_glyphs_over_pages": Case(
        lambda: showing(b"    ", pages=5), TOO_MUCH, AT_GLYPHS, (("MAX_GLYPHS", 10),)
    ),
    "T600_text_over_pages": Case(
        lambda: showing(b"abcd", pages=5), TOO_MUCH, AT_TEXT, (("MAX_TEXT_CHARS", 10),)
    ),
    # the rest of the probe: harmless, or refused before any budget
    "E_image": Case(image_bomb, None, next_to_nothing_decoded),
    "F_nested_arrays": Case(
        lambda: xref_stream_pdf(
            PAGES | {3: PAGES[3][:-2] + b"/Probe " + b"[" * 200_000 + b"]" * 200_000 + b" >>"}, {}
        ),
        None,
        inside_every_budget,
    ),
    "G_page_tree_cycle": Case(
        lambda: xref_stream_pdf(
            PAGES | {2: b"<< /Type /Pages /Kids [3 0 R 2 0 R] /Count 2 >>"}, {}
        ),
        None,
        inside_every_budget,
    ),
    "J_101_pages": Case(
        lambda: drawing_pdf(b"n", pages=101), ErrorCode.TOO_MANY_PAGES, before_any_content_ran
    ),
    "K_page_count_lies": Case(
        lambda: xref_stream_pdf(
            PAGES | {2: b"<< /Type /Pages /Kids [3 0 R] /Count 10000000 >>"}, {}
        ),
        None,
        inside_every_budget,
    ),
    "L_long_annotation": Case(
        lambda: xref_stream_pdf(
            PAGES
            | {
                3: PAGES[3][:-2] + b"/Annots [6 0 R] >>",
                6: b"<< /Type /Annot /Subtype /Text /Rect [0 0 9 9] /Contents (%s) >>"
                % (b"a" * (2 * MIB)),
            },
            {},
        ),
        None,
        inside_every_budget,
    ),
    "M_xref_size": Case(
        lambda: _raw_pdf(PAGES).replace(b"/Size 6", b"/Size 2000000000"),
        None,
        inside_every_budget,
    ),
    # The cross-reference table (5-B review)
    "xref_index_ranges": Case(lambda: index_pdf(20_000, 2_000), TOO_MUCH, at_the_price_limit),
    "xref_chained_sections": Case(chained_sections, TOO_MUCH, at_the_price_limit),
    "xref_prev_loop": Case(lambda: looping_pdf(10_000), None, inside_every_budget),
    "xref_repeated_section": Case(
        lambda: repeated_section_pdf(100), MALFORMED, before_any_content_ran
    ),
    "xref_runaway_entry": Case(lambda: runaway_pdf(100), MALFORMED, before_any_content_ran),
    "xref_nested_objects": Case(lambda: nested_pdf(100), MALFORMED, before_any_content_ran),
    "xref_walked_entries": Case(lambda: pageless_pdf(20_000_000), TOO_MUCH, at_the_price_limit),
    # What a font build and the page tree walk (5-B review)
    **{
        f"font_{name}": Case(partial(listed_pdf, entries), TOO_MUCH, at_the_price_limit)
        for name, entries in FONT_LISTS.items()
    },
    "truetype_tables": Case(many_tables, TOO_MUCH, at_the_price_limit),
    "truetype_empty_segments": Case(empty_segments, TOO_MUCH, at_the_price_limit),
    "page_tree_keys": Case(lambda: wide_tree_pdf(20_000, 5_000), TOO_MUCH, at_the_price_limit),
    "resource_keys": Case(
        lambda: drawing_pdf(b"/Fm1 Do " * 2000, form(b"n", keys(20_000))),
        TOO_MUCH,
        at_the_price_limit,
    ),
    "font_keys": Case(keyed_font, TOO_MUCH, at_the_price_limit),
    "shared_page_list": Case(
        lambda: shared_list_pdf("MediaBox", b"0 " * 30_000), TOO_MUCH, at_the_price_limit
    ),
    "reference_loop": Case(self_reference, NO_TEXT, inside_every_budget),
    "lists_doubled": Case(doubled_box, MALFORMED, before_any_content_ran),
    "image_attributes": Case(coloured_image, NO_TEXT, inside_every_budget),
    "marked_content_id": Case(listed_mcid, None, inside_every_budget),
    "information_keys": Case(shared_title, None, inside_every_budget),
    "shared_resources": Case(shared_resources, NO_TEXT, inside_every_budget),
    "annotation_blanks": Case(shared_blanks, NO_TEXT, inside_every_budget),
    "information_runaway": Case(
        lambda: runaway_info_pdf(100), MALFORMED, after_a_few_runaway_reads
    ),
    "unicode_map_copies": Case(
        lambda: mapped_pdf(
            b"begincmap 1 beginbfrange <0000> <FFFF> <%s> endbfrange endcmap" % (b"0041" * 100_000)
        ),
        TOO_MUCH,
        at_the_decode_budget,
    ),
    "password_check": Case(
        lambda: aes_pdf(b"u" * 4_000_000), ErrorCode.ENCRYPTED_PDF, before_any_content_ran
    ),
    # DOCX
    "docx_zip_of_zeros": Case(
        lambda: expanding(b"\x00", 101),
        ErrorCode.ARCHIVE_TOO_LARGE,
        unopened(MAX_ARCHIVE_BYTES),
    ),
    "docx_zip_of_blanks": Case(lambda: expanding(b" ", 17), TOO_MUCH, unopened(MAX_DOCX_XML_BYTES)),
    "docx_many_runs": Case(
        lambda: build_docx("<w:p>" + "<w:r/>" * (MAX_DOCX_XML_BYTES // 6 + 1) + "</w:p>"),
        TOO_MUCH,
        unopened(MAX_DOCX_XML_BYTES),
    ),
    "docx_billion_laughs": Case(laughs, MALFORMED, by_the_xml_reader),
    "docx_external_entity": Case(
        lambda: entities('<!ENTITY x SYSTEM "file:///nowhere">', "x"), MALFORMED, by_the_xml_reader
    ),
    "docx_deep_nesting": Case(
        lambda: build_docx("<w:sdt><w:sdtContent>" * 100_000 + "</w:sdtContent></w:sdt>" * 100_000),
        MALFORMED,
        by_the_xml_reader,
    ),
    "docx_note_relationships": Case(many_note_relationships, None, with_each_part_read_once),
    "docx_many_parts": Case(
        lambda: build_docx(
            "<w:p/>", [(f"word/{n}.x", "a/b", "t", b"") for n in range(MAX_DOCX_MEMBERS)]
        ),
        TOO_MUCH,
        before_any_member_was_read,
    ),
}


def through_the_child(data: bytes) -> dict[str, object]:
    child = CappedProcess([sys.executable, "-m", "app.parse_worker"], PARSE_MEMORY_MIB * MIB)
    try:
        out, _ = child.popen.communicate(data, timeout=HANG_GUARD)
    except subprocess.TimeoutExpired:
        pytest.fail(f"the parse child ran past {HANG_GUARD} s")
    finally:
        child.kill()  # nothing to end after a normal exit
        child.popen.wait()
        child.close()
    return json.loads(out)


@pytest.mark.parametrize("case", list(CASES.values()), ids=list(CASES))
def test_each_bomb_class_stays_closed(
    case: Case, seen: Seen, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = case.build()
    if not case.lowered:
        answer = through_the_child(data)
        assert answer.get("error") == case.code
        assert ("document" in answer) == (case.code is None)
        assert "peak" in answer or sys.platform != "linux"
        assert answer.get("peak", 0) <= PEAK_MIB * MIB
    for name, value in case.lowered:
        monkeypatch.setattr(pdf_module, name, value)
    if case.code is None:
        parse_document(data)
    else:
        with pytest.raises(ParseError) as exc:
            parse_document(data)
        assert exc.value.code == case.code
    case.stopped(seen)
