from __future__ import annotations

import io
import logging
import re
import statistics
import zlib
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from itertools import accumulate, chain, groupby, islice, pairwise
from typing import BinaryIO, Literal

import pdfplumber
from pdfminer import pdfdocument, pdffont, pdfinterp, pdfpage
from pdfminer.ascii85 import ascii85decode, asciihexdecode
from pdfminer.cmapdb import CMapParser
from pdfminer.converter import PDFLayoutAnalyzer
from pdfminer.pdfdocument import (
    PDFBaseXRef,
    PDFDocument,
    PDFPasswordIncorrect,
    PDFStandardSecurityHandlerV5,
    PDFXRef,
    PDFXRefStream,
)
from pdfminer.pdfexceptions import PDFNotImplementedError
from pdfminer.pdffont import PDFFont, TrueTypeFont, Type1FontHeaderParser
from pdfminer.pdfinterp import PDFContentParser, PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser, PDFStreamParser
from pdfminer.pdftypes import (
    LITERALS_ASCII85_DECODE,
    LITERALS_ASCIIHEX_DECODE,
    LITERALS_CCITTFAX_DECODE,
    LITERALS_DCT_DECODE,
    LITERALS_FLATE_DECODE,
    LITERALS_JBIG2_DECODE,
    LITERALS_JPX_DECODE,
    LITERALS_LZW_DECODE,
    LITERALS_RUNLENGTH_DECODE,
    PDFObjRef,
    PDFStream,
    dict_value,
    int_value,
    resolve1,
    stream_value,
)
from pdfminer.psexceptions import PSException
from pdfminer.psparser import KWD, PSKeyword, PSLiteral
from pdfminer.utils import apply_png_predictor, apply_tiff_predictor, choplist, nunpack
from pdfplumber import page as plumber_page
from pdfplumber import pdf as plumber_pdf
from pdfplumber.page import Page
from pdfplumber.utils import pdfinternals
from pdfplumber.utils.exceptions import MalformedPDFException, PdfminerException

from app.parsing.assemble import TextAssembler
from app.parsing.detect import pdf_start
from app.parsing.errors import (
    MAX_DECODED_BYTES,
    MAX_DECODED_CONTENT_BYTES,
    MAX_DRAWS,
    MAX_GLYPHS,
    MAX_OPERATORS,
    MAX_PAGE_GLYPHS,
    MAX_PAGE_OPERATORS,
    MAX_PDF_PAGES,
    MAX_PRICED_NANOSECONDS,
    MAX_REPLAYED_OPERATORS,
    MAX_TEXT_CHARS,
    ErrorCode,
    ParseError,
    WarningCode,
)
from app.parsing.model import BlockKind, ParsedDocument, ParseWarning

# Amendment A7: a line pitch above this multiple of the page's median pitch starts a block.
PITCH_SPLIT_RATIO = 1.3
# Amendment A8 and the 1-B spec: a gutter is a strip at least this wide (points) that at most
# 40 percent of the rows touch, whose right edge lies in the middle 60 percent of the page.
GUTTER_MIN_WIDTH = 12.0
GUTTER_MAX_ROW_SHARE = 0.4
GUTTER_ZONE = (0.2, 0.8)
MIN_ROWS_AROUND_GUTTER = 2
EDGE_TOLERANCE = 1.0  # points of float noise at a column edge
INDENT_CHARS = 2  # a left edge further than this many median characters from the column edge

# Amendment A7 and part 2-0D: a line that opens with a list item marker, then a space or a tab
# and some text, starts a block. This is the one place the markers are listed. The numbering
# group is what parser 1.1.0 knew (1. 1.1 1.1.1. (a) (iv) (3)). The item group is what 1.2.0
# adds: the closing-bracket and full-stop forms that typed lists use (a) 1) iv) A. ii.) and a
# bullet glyph. Bare numbers are no marker, so "30 days" at the start of a wrapped line does not
# split. U+2022 is the bullet seen in the real files. The rest of the set is the usual bullet
# shapes and was not measured.
_BULLETS = (
    "\N{BULLET}\N{WHITE BULLET}\N{BLACK SMALL SQUARE}\N{BLACK CIRCLE}\N{WHITE CIRCLE}"
    "\N{BLACK SQUARE}\N{BLACK RIGHT-POINTING POINTER}\N{MIDDLE DOT}"
    + chr(0xF0B7)  # the bullet of the Symbol font, which has no name
)
_MARKER = re.compile(
    r"(?:(?P<numbering>\d+(?:\.\d+)+\.?|\d+\.|\([A-Za-z0-9]{1,4}\))"
    r"|(?P<item>\d+\)|[a-z]\)|[ivx]{2,4}\)|[A-Z]\.|[IVX]{2,4}\.|[ivx]{1,4}\.|[" + _BULLETS + r"]))"
    r"[ \t]+(?P<next>\S+)"
)
_INITIAL = re.compile(r"[A-Z]\.")
_AMOUNT_WORDS = frozenset({"lakh", "lakhs", "crore", "crores", "per", "percent", "%", "times"})


def _marker(text: str) -> str | None:
    """Which group of marker opens the line, "numbering" or "item", or None. A line that only
    looks like a marker has none: a section reference that wrapped onto a new line (`4.2 of this
    Agreement`, `S. 138`), an initial in a name (`A. K. Sharma`, `R. S.`) or the number of an
    amount that wrapped (`1.5 per cent`)."""
    found = _MARKER.match(text)
    if found is None:
        return None
    token, word = found["numbering"] or found["item"], found["next"]
    if (
        word == "of"
        or (_INITIAL.fullmatch(token) and (_INITIAL.fullmatch(word) or word[0].isdigit()))
        or (token[0].isdigit() and word in _AMOUNT_WORDS)
    ):
        return None
    return "numbering" if found["numbering"] else "item"


# Amendment A9: a line whose middle sits in the top or bottom share of the page height is a
# header or footer candidate, and so is a page number that is the first or last row of the page.
# A candidate shaped like a page number is decoration at any page count: 3, Page 3,
# Page 3 of 10, 3/10 or - 3 -. Any other candidate must repeat.
MARGIN_SHARE = 0.08
MIN_REPEATS = 3  # pages, or half the pages when that is more
_PAGE_NUMBER = re.compile(
    r"[\s\-\N{EN DASH}\N{EM DASH}]*(?:page\s+)?\d{1,3}(?:\s*(?:of|/)\s*\d{1,3})?"
    r"[\s\-\N{EN DASH}\N{EM DASH}]*",
    re.IGNORECASE,
)

# Amendment A10: a page the images cover by more than this share is image-dominant. With fewer
# than SCANNED_MAX_CHARS characters outside the margins it is scanned. With fewer than
# PARTIAL_MAX_CHARS the document is partial, so a searchable scan (a page image over a real
# text layer) stays usable.
IMAGE_DOMINANT = 0.5
SCANNED_MAX_CHARS = 20
PARTIAL_MAX_CHARS = 200

# A glyph the font has no text for reaches us as (cid:N). A page is unreadable when more than
# this share of its glyphs are such tokens, and the file is partial.
UNMAPPED_MAX_SHARE = 0.25
_UNMAPPED = re.compile(r"\(cid:\d+\)")

_FLATE_CHUNK = 64 * 1024  # bytes of Flate output read per step while measuring a stream (A11)
_GROWING_FILTERS = (*LITERALS_FLATE_DECODE, *LITERALS_LZW_DECODE, *LITERALS_RUNLENGTH_DECODE)

# 5-B1 and 5-B2: a filter stage written in pure Python pays budget bytes for each byte it reads,
# before it runs: 32 times its seconds per MiB on its worst input, rounded up (BuildLog 5-B2).
# It then reads 24 MiB / cost at most, so no stage runs much past 0.75 s.
_LZW_COST = 16  # clear codes
_PNG_COST = 12  # Paeth rows
_ASCII85_COST = 6  # five-character groups
_RUNLENGTH_COST = 4  # one-byte runs
_TIFF_COST = 4
# 5-B2: the Python work pdfminer does outside the content operators, priced in nanoseconds
# from its slowest measured input (BuildLog 5-B2) and charged before it runs. Per byte parsed:
_CMAP_NS = 3920  # a ToUnicode or encoding map, each time a font is built from it
_OBJSTM_NS = 4492  # an object stream, each time it is parsed
_TYPE1_NS = 5200  # the program of a Type 1 font with no encoding, each time the font is built
# Per item:
_RANGE_NS = 1630  # an entry a range adds, to a map or to the widths of a font
_FONT_NS = 121_000  # a font built
_ITEM_NS = 1200  # an item of a list walked to build a font or a page, such as a width
_NAME_NS = 100  # a character of a glyph name in /Differences, which is split and looked up
_READ_NS = 1500  # a read of a TrueType program: its tables, subtables and segments
_READ_BYTE_NS = 150  # each byte of such a read
_KEY_NS = 100  # a key of a page tree node, a font or a resource dictionary, each walk or copy
_RESOURCE_NS = 623  # a resource entry set up for a page or a form, at each draw
_OPEN_NS = 100_000  # a content stream opened, for a page, a list of streams or a form drawn
_REPLAY_NS = 3500  # a byte of a content stream run again, which is read in full at each run
# 5-B review: an object looked up in a cross-reference table. A failed lookup is never kept, so
# each reference to a missing object walks every table again.
_LOOKUP_NS = 2000  # one table asked for one object
_INDEX_NS = 100  # an /Index range of a stream table, walked until one holds the object
_ENTRY_NS = 250  # an entry /Index declares, each time a stream table is walked to find pages
_MAX_REFERENCES = 32  # references followed to reach one object. Real files use one
_PAGE_LISTS = ("MediaBox", "CropBox", "TrimBox", "BleedBox", "ArtBox", "Contents", "Annots")
_RESOURCE_KEYS = ("Font", "ColorSpace", "ProcSet", "XObject")  # the ones init_resources reads
_IMAGE_FILTERS = (
    *LITERALS_CCITTFAX_DECODE,
    *LITERALS_DCT_DECODE,
    *LITERALS_JBIG2_DECODE,
    *LITERALS_JPX_DECODE,
)
_LZW_BASE = [bytes((c,)) for c in range(256)] + [b"", b""]  # 256 clears the table, 257 is a no-op
_LZW_WIDTHS = {511: 10, 1023: 11, 2047: 12}  # the code width from this table length on
_LZW_ENTRIES = 4096  # a 12-bit code reaches no entry past this
# The decode budget left to the file _read is reading. None outside it, so a stream decoded
# anywhere else has no limit.
_decode_left: ContextVar[int | None] = ContextVar("decode_left", default=None)

# Both libraries put raw document bytes into log records and exception text (A1).
for _name in ("pdfminer", "pdfplumber"):
    logging.getLogger(_name).setLevel(logging.CRITICAL + 1)

# The closed tuple of library errors (A1). PSException is the base of every pdfminer error.
_LIBRARY_ERRORS = (
    PdfminerException,
    MalformedPDFException,
    PSException,
    TypeError,
    ValueError,
    AttributeError,
    AssertionError,
    KeyError,
    IndexError,
)


@dataclass(frozen=True, slots=True)
class _Box:
    """The text of a word or of a line of words, with its box in points from the page's top left."""

    text: str
    x0: float
    x1: float
    top: float
    bottom: float


@dataclass(frozen=True, slots=True)
class _Page:
    width: float
    height: float
    words: list[_Box]
    image_share: float  # 0 to 1, the share of the page area that images cover


def _decoded_length(stream: PDFStream, limit: int) -> int:
    """The length of a stream after Flate, read in chunks and abandoned once it passes limit.
    Leading ASCII85 and ASCIIHex filters are undone first, since they never grow the data and
    producers such as reportlab put them in front of Flate. A second filter that can grow the
    data (Flate, LZW or RunLength) is counted as past the limit: pdfminer inflates each stage
    in full, and a content stream has no use for such a chain. Any other filter counts the
    stored length, which can only understate it (A11)."""
    names = [name for name, _ in stream.get_filters()]
    if sum(name in _GROWING_FILTERS for name in names) > 1:
        return limit + 1
    data = stream.get_rawdata() or b""
    if stream.decipher and stream.objid is not None and stream.genno is not None:
        data = stream.decipher(stream.objid, stream.genno, data, stream.attrs)
    total = 0
    try:
        while names and names[0] in (*LITERALS_ASCII85_DECODE, *LITERALS_ASCIIHEX_DECODE):
            if names.pop(0) in LITERALS_ASCIIHEX_DECODE:
                data = asciihexdecode(data)
            elif data.count(b"z") > limit // 4:  # each is four bytes: do not build them to count
                return limit + 1
            else:
                data = ascii85decode(data)
        if not names or names[0] not in LITERALS_FLATE_DECODE:
            return len(data)
        inflater = zlib.decompressobj()
        while total <= limit:
            chunk = inflater.decompress(data, _FLATE_CHUNK)
            total += len(chunk)
            data = inflater.unconsumed_tail
            if len(chunk) < _FLATE_CHUNK:  # output was not capped, so none is waiting
                break
    except (zlib.error, ValueError):
        pass  # pdfminer keeps what a damaged stream yields, so what was counted stands
    return total


def _content_streams(page: PDFPage, seen: set[object]) -> Iterator[PDFStream]:
    """A page's content streams, then every Form XObject reachable from its resources, nested
    forms included. `seen` spans the document, so a shared stream is yielded once and a form
    that draws itself ends."""

    def first_visit(stream: PDFStream) -> bool:
        key = stream.objid if stream.objid is not None else id(stream)
        if key in seen:
            return False
        seen.add(key)
        return True

    for item in page.contents:
        stream = resolve1(item)
        if isinstance(stream, PDFStream) and first_visit(stream):
            yield stream
    scopes: list[object] = [page.resources]
    while scopes:
        resources = resolve1(scopes.pop())
        xobjects = resolve1(resources.get("XObject")) if isinstance(resources, dict) else None
        # One dictionary can serve every page and form, so each is walked once (5-B review).
        if not isinstance(xobjects, dict) or ("XObject", id(xobjects)) in seen:
            continue
        seen.add(("XObject", id(xobjects)))
        for item in xobjects.values():
            form = resolve1(item)
            is_form = isinstance(form, PDFStream) and (
                getattr(resolve1(form.get("Subtype")), "name", None) == "Form"
            )
            if is_form and first_visit(form):
                yield form
                scopes.append(form.get("Resources"))


def _check_budget(pages: list[PDFPage]) -> None:
    """Amendment A11. Stops at the first stream that takes the running total past the budget,
    so a compressed bomb is never decoded in full."""
    left = MAX_DECODED_CONTENT_BYTES
    seen: set[object] = set()
    for page in pages:
        for stream in _content_streams(page, seen):
            left -= _decoded_length(stream, left)
            if left < 0:
                raise ParseError(ErrorCode.TOO_MUCH_TEXT)


def _spend(size: int) -> None:
    """Takes size bytes from the decode budget of the file being read (5-B1)."""
    left = _decode_left.get()
    if left is not None:
        _decode_left.set(left - size)
        if left < size:
            raise ParseError(ErrorCode.TOO_MUCH_TEXT)


def _inflate(data: bytes) -> bytes:
    """What pdfminer makes of a Flate stream, in one linear pass that spends each chunk as it
    comes out. pdfminer tries zlib.decompress, and after any error feeds the stream to zlib one
    byte at a time: that keeps the output of a stream that stops early, and of one whose error
    lies in its last three bytes (the checksum), and gives nothing for an error before them.
    That fallback is quadratic (8.5 s for 16 KB), so it is never called."""
    inflater = zlib.decompressobj()
    out = bytearray()
    cut = max(len(data) - 3, 0)
    pieces = [data[:cut], *(data[i : i + 1] for i in range(cut, len(data)))]
    for number, piece in enumerate(pieces):
        try:
            while True:
                chunk = inflater.decompress(piece, _FLATE_CHUNK)
                _spend(len(chunk))
                out += chunk
                piece = inflater.unconsumed_tail
                if len(chunk) < _FLATE_CHUNK:  # output was not capped, so none is waiting
                    break
        except zlib.error:
            return bytes(out) if number else b""
    return bytes(out)


def _lzw(data: bytes) -> bytes:
    """What pdfminer's lzwdecode makes of data. pdfminer's decoder rebuilds its table at every
    clear code and copies the whole table into a debug call at every code: 225 KB of clear
    codes took 10 s, and 62 KB of one-byte codes 6 s, for next to no output. Entries past the
    4,096 a code can reach are not kept, where pdfminer keeps adding them."""
    _spend(_LZW_COST * len(data))
    out = bytearray()
    table: list[bytes] = []
    previous = b""
    width = 9
    buffer = held = 0
    for byte in data:
        buffer = buffer << 8 | byte
        held += 8
        if held < width:
            continue
        held -= width
        code = buffer >> held
        buffer &= (1 << held) - 1
        if code == 256:
            table, previous, width = _LZW_BASE.copy(), b"", 9
            continue
        if code == 257:
            continue
        if not previous:
            entry = table[code]  # IndexError, as in pdfminer, if no clear code came first
        else:
            if code < len(table):
                entry = table[code]
            elif code == len(table):
                entry = previous + previous[:1]
            else:
                break  # pdfminer ends the data at a code past the table
            if len(table) < _LZW_ENTRIES:
                table.append(previous + entry[:1])
                width = _LZW_WIDTHS.get(len(table), width)
        previous = entry
        _spend(len(entry))
        out += entry
    return bytes(out)


def _runlength(data: bytes) -> bytes:
    """What pdfminer's rldecode makes of data, spent run by run. pdfminer builds the output as
    a list of ints, 8 bytes each. A run cut short by the end of the data keeps what is there,
    where pdfminer raises."""
    _spend(_RUNLENGTH_COST * len(data))
    out = bytearray()
    index = 0
    while index < len(data) and data[index] != 128:
        length = data[index]
        if length < 128:
            run = data[index + 1 : index + length + 2]
            index += length + 2
        else:
            run = data[index + 1 : index + 2] * (257 - length)
            index += 2
        _spend(len(run))
        out += run
    return bytes(out)


def _predict(params: dict[str, object], data: bytes) -> bytes:
    """pdfminer's predictor step. Both predictors loop in pure Python, and the PNG one first
    builds a list of Columns entries, so it pays for both before it runs."""
    predictor = int_value(params["Predictor"])
    if predictor == 1:
        return data
    colors = int_value(params.get("Colors", 1))
    columns = int_value(params.get("Columns", 1))
    bits = int_value(params.get("BitsPerComponent", 8))
    if predictor == 2:
        _spend(_TIFF_COST * len(data))
        return apply_tiff_predictor(colors, columns, bits, data)
    if predictor >= 10:
        _spend(_PNG_COST * (len(data) + max(columns, 0)))
        return apply_png_predictor(predictor, colors, columns, bits, data)
    raise PDFNotImplementedError


def _decode(self: PDFStream) -> None:
    """Stands in for PDFStream.decode of pdfminer.six 20260107, the pinned version, which every
    stream pdfminer reads passes through: page content and forms, object and cross-reference
    streams, fonts and CMaps. It keeps pdfminer's filters and their order, and puts the stages
    that can grow under the file's decode budget (5-B1). Their output is pdfminer's, except that
    a CCITT fax stream stays as stored, as pdfminer leaves the other image codecs: the parser
    never reads an image, and pdfminer's fax decoder took 128 s over 200 bytes."""
    data = self.rawdata or b""
    if self.decipher:
        data = self.decipher(self.objid, self.genno, data, self.attrs)
    for name, params in self.get_filters():
        if name in LITERALS_FLATE_DECODE:
            data = _inflate(data)
        elif name in LITERALS_LZW_DECODE:
            data = _lzw(data)
        elif name in LITERALS_RUNLENGTH_DECODE:
            data = _runlength(data)
        elif name in LITERALS_ASCII85_DECODE:
            _spend(_ASCII85_COST * len(data))
            data = ascii85decode(data)
        elif name in LITERALS_ASCIIHEX_DECODE:
            data = asciihexdecode(data)
        elif name not in _IMAGE_FILTERS:
            raise PDFNotImplementedError  # Crypt and unknown filters, as in pdfminer
        if params and "Predictor" in params:
            data = _predict(params, data)
    self.data = data
    self.rawdata = None


PDFStream.decode = _decode


@dataclass(slots=True)
class _Work:
    """What the interpreter has run so far for the file _read is reading (5-B2)."""

    ran: set[int] = field(default_factory=set)  # every content stream run at least once
    operators: int = 0
    page_start: int = 0  # operators when the page being read began
    replayed: int = 0  # run from a stream in ran, so the same bytes again
    draws: int = 0  # Do, which draws a form or an image
    nanoseconds: int = 0  # the priced work outside the operators
    parsed: int = 0  # bytes of the file parsed as cross-reference sections and objects
    glyphs: int = 0  # drawn, in forms and again included
    page_glyph_start: int = 0  # glyphs when the page being read began
    characters: int = 0  # code points of those glyphs' text that are not whitespace
    information_failed: bool = False  # a value of the document information raised


_work: ContextVar[_Work | None] = ContextVar("work", default=None)
_DO = KWD(b"Do")


def _charge(nanoseconds: int) -> None:
    """Adds priced work to the count of the file being read, and stops it past the limit."""
    work = _work.get()
    if work is not None:
        work.nanoseconds += nanoseconds
        if work.nanoseconds > MAX_PRICED_NANOSECONDS:
            raise ParseError(ErrorCode.TOO_MUCH_TEXT)


class _CountedParser(PDFContentParser):
    """Takes the place of PDFContentParser in PDFPageInterpreter.execute of pdfminer.six
    20260107, the pinned version, which runs page content and every form each time it is
    drawn. Counts each operator before the interpreter runs it, and prices each stream opened
    (5-B2), with the bytes of one run again (5-B3). The lexer opens the next stream to see where
    a token with no byte after it ends, so that last operator counts as run again, or not, with
    the stream that follows: the count of runs again is off by one at such a boundary, in either
    direction. A file can hide one operator of each stream that way, but that operator still
    counts toward the page and file totals, and the stream is still priced as an open."""

    replaying = False

    def get_inline_data(self, pos: int, target: bytes = b"EI") -> tuple[int, bytes]:
        """PDFContentParser.get_inline_data of the pinned pdfminer with the data kept in a
        bytearray. pdfminer appends to a bytes object, which copies all of it at each append:
        400,000 bytes that each start a false end took 2.6 s, and the time grows with the
        square of the length (BuildLog 5-B2)."""
        self.seek(pos)
        i = 0
        data = bytearray()
        while i <= len(target):
            self.fillbuf()
            if i:
                c = self.buf[self.charpos : self.charpos + 1]
                data += c
                self.charpos += 1
                if (len(target) <= i and c.isspace()) or (
                    i < len(target) and c == target[i : i + 1]
                ):
                    i += 1
                else:
                    i = 0
            else:
                try:
                    j = self.buf.index(target[0], self.charpos)
                    data += self.buf[self.charpos : j + 1]
                    self.charpos = j + 1
                    i = 1
                except ValueError:
                    data += self.buf[self.charpos :]
                    self.charpos = len(self.buf)
        return pos, re.sub(rb"(\x0d\x0a|[\x0d\x0a])$", b"", bytes(data[: -(len(target) + 1)]))

    def fillfp(self) -> bool:
        opened = super().fillfp()
        work = _work.get()
        if opened and work is not None:
            stream = stream_value(self.streams[self.istream - 1])
            self.replaying = stream.objid in work.ran  # objid is never None in execute
            work.ran.add(stream.objid)
            _charge(_OPEN_NS)  # operators alone miss a list of streams that hold none
            if self.replaying:  # and miss operands, of which one array can hold millions
                _charge(_REPLAY_NS * len(stream.get_data()))
        return opened

    def do_keyword(self, pos: int, token: PSKeyword) -> None:
        work = _work.get()
        if work is not None:
            work.operators += 1
            work.replayed += self.replaying
            work.draws += token is _DO
            if (
                work.operators > MAX_OPERATORS
                or work.operators - work.page_start > MAX_PAGE_OPERATORS
                or work.replayed > MAX_REPLAYED_OPERATORS
                or work.draws > MAX_DRAWS
            ):
                raise ParseError(ErrorCode.TOO_MUCH_TEXT)
        super().do_keyword(pos, token)


pdfinterp.PDFContentParser = _CountedParser  # type: ignore[misc]
_make_glyph = PDFLayoutAnalyzer.render_char


def _inked(text: str) -> int:
    """The code points of text that are not whitespace, each of which reaches source_text."""
    return len("".join(text.split()))


def _render_char(self: PDFLayoutAnalyzer, *args: object, **kwargs: object) -> float:
    """Stands in for PDFLayoutAnalyzer.render_char of pdfminer.six 20260107, where every glyph a
    page or a form draws becomes an LTChar, each time it is drawn. Counts each one and stops past
    a limit, before layout holds the page (5-B3)."""
    advance = _make_glyph(self, *args, **kwargs)
    work = _work.get()
    if work is not None:
        work.glyphs += 1
        work.characters += _inked(self.cur_item._objs[-1].get_text())
        if (
            work.characters > MAX_TEXT_CHARS
            or work.glyphs > MAX_GLYPHS
            or work.glyphs - work.page_glyph_start > MAX_PAGE_GLYPHS
        ):
            raise ParseError(ErrorCode.TOO_MUCH_TEXT)
    return advance


PDFLayoutAnalyzer.render_char = _render_char  # type: ignore[method-assign]


class _PricedCMapParser(CMapParser):
    """Takes the place of CMapParser in pdffont of pdfminer.six 20260107, the pinned version,
    which parses a font's ToUnicode map or embedded encoding each time it builds the font. The
    parse pays for the bytes it reads before it runs, and a range pays for the entries it adds
    before it adds them: one short line can name four billion codes (5-B2). A range that counts
    up from one destination copies it for every code, so what it copies past 8 bytes, longer
    than any real one, comes out of the decode budget (5-B review)."""

    def run(self) -> None:
        _charge(_CMAP_NS * len(self.fp.getbuffer()))  # fp is the BytesIO pdffont made
        super().run()

    def do_keyword(self, pos: int, token: PSKeyword) -> None:
        cid = token is self.KEYWORD_ENDCIDRANGE
        if (cid or token is self.KEYWORD_ENDBFRANGE) and self._in_cmap:  # else it is ignored
            entries = copied = 0
            for start, end, code in choplist(3, [obj for _, obj in self.curstack]):
                if not (
                    isinstance(start, bytes) and isinstance(end, bytes) and len(start) == len(end)
                ):
                    continue  # pdfminer skips it
                if cid:  # it counts from the last four bytes, and skips a range whose rest differs
                    if start[:-4] != end[:-4] or not isinstance(code, int):
                        continue
                    span = nunpack(end[-4:]) - nunpack(start[-4:]) + 1
                else:
                    span = nunpack(end) - nunpack(start) + 1
                    span = min(span, len(code)) if isinstance(code, list) else span
                    if isinstance(code, bytes):
                        copied += max(span, 0) * max(len(code) - 8, 0)
                entries += max(span, 0)
            _charge(_RANGE_NS * entries)
            if copied:
                _spend(copied)
        super().do_keyword(pos, token)


pdffont.CMapParser = _PricedCMapParser  # type: ignore[misc]


class _PricedStreamParser(PDFStreamParser):
    """Takes the place of PDFStreamParser in pdfdocument of pdfminer.six 20260107, which parses a
    whole object stream the first time it reads an object from it, and again when it rebuilds a
    broken cross-reference table. Each parse pays for the bytes before it runs (5-B2)."""

    def __init__(self, data: bytes) -> None:
        _charge(_OBJSTM_NS * len(data))
        super().__init__(data)


pdfdocument.PDFStreamParser = _PricedStreamParser  # type: ignore[misc]


_follow_xref = PDFDocument.read_xref_from


def _read_xref_once(
    self: PDFDocument, parser: PDFParser, start: int, xrefs: list[PDFBaseXRef]
) -> None:
    """Stands in for PDFDocument.read_xref_from of pdfminer.six 20260107, which follows /Prev
    and /XRefStm with no memory, so a section that names itself was parsed until Python refused
    to recurse further. A section already read from this offset is not read again (5-B review)."""
    read = self.__dict__.setdefault("_read_from", set())
    if start not in read:
        read.add(start)
        _follow_xref(self, parser, start, xrefs)


def _count_parsed(parser: PDFParser, start: int) -> None:
    """Counts what the parser read of the file from start. The cross-reference sections and the
    objects of a real file do not overlap, so parsing twice the file is enough (5-B review)."""
    work = _work.get()
    if work is not None:
        work.parsed += max(parser.bufpos + parser.charpos - start, 0)
        if work.parsed > 2 * len(parser.fp.getbuffer()):  # fp is the BytesIO of _read
            raise ParseError(ErrorCode.MALFORMED_FILE)


def _counted_load(load: Callable[..., None]) -> Callable[..., None]:
    def counted(self: PDFBaseXRef, parser: PDFParser) -> None:
        start = parser.bufpos + parser.charpos
        load(self, parser)
        _count_parsed(parser, start)  # different offsets can lead into one section, past blanks

    return counted


_parse_object = PDFDocument._getobj_parse


def _counted_parse(self: PDFDocument, pos: int, objid: int) -> object:
    """Stands in for PDFDocument._getobj_parse of pdfminer.six 20260107, which reads on to the
    next "obj" when the number at pos is not the one asked for, to the end of the file if there
    is none, and keeps no failure. An entry can also point inside another object."""
    try:
        return _parse_object(self, pos, objid)
    finally:
        _count_parsed(self._parser, pos)


def _priced_get_pos(find: Callable[..., tuple]) -> Callable[..., tuple]:
    def priced(self: PDFBaseXRef, objid: int) -> tuple:
        _charge(_LOOKUP_NS + _INDEX_NS * len(getattr(self, "ranges", ())))
        return find(self, objid)

    return priced


_walk_entries = PDFXRefStream.get_objids


def _priced_objids(self: PDFXRefStream) -> Iterable[int]:
    """Stands in for PDFXRefStream.get_objids of pdfminer.six 20260107, which walks every entry
    /Index declares when the pages of a file are looked for among all its objects."""
    _charge(_ENTRY_NS * sum(max(count, 0) for _, count in self.ranges))
    return _walk_entries(self)


PDFXRefStream.get_objids = _priced_objids  # type: ignore[method-assign]
PDFDocument.read_xref_from = _read_xref_once  # type: ignore[method-assign]
PDFDocument._getobj_parse = _counted_parse  # type: ignore[method-assign]
for _table in (PDFXRef, PDFXRefStream):
    _table.load = _counted_load(_table.load)  # type: ignore[method-assign]
    _table.get_pos = _priced_get_pos(_table.get_pos)  # type: ignore[method-assign]


class _PricedType1Parser(Type1FontHeaderParser):
    """Takes the place of Type1FontHeaderParser in pdffont of pdfminer.six 20260107, which reads
    the encoding out of the program of a Type 1 font with no /Encoding each time it builds the
    font, and reads all of it. The parse pays for the bytes before it runs (5-B2)."""

    def get_encoding(self) -> dict[int, str]:
        _charge(_TYPE1_NS * len(self.fp.getbuffer()))  # fp is the BytesIO pdffont made
        return super().get_encoding()


pdffont.Type1FontHeaderParser = _PricedType1Parser  # type: ignore[misc]


class _PricedEntries:
    """The code to glyph table that a TrueType cmap parse fills, charging for each entry set."""

    def __init__(self, entries: dict[int, int]) -> None:
        self.entries = entries

    def __setitem__(self, code: int, glyph: int) -> None:
        _charge(_RANGE_NS)
        self.entries[code] = glyph

    def update(self, pairs: Iterable[tuple[int, int]]) -> None:
        for code, glyph in pairs:
            self[code] = glyph


def _priced_entries(parse: Callable[..., None]) -> Callable[..., None]:
    def priced(self: TrueTypeFont, fp: BinaryIO, char2gid: dict[int, int]) -> None:
        parse(self, fp, _PricedEntries(char2gid))

    return priced


class _PricedReads:
    """A font program that charges each read. Every loop of the TrueType parse reads from it: the
    table directory, the subtables and their segments, those that map nothing included."""

    def __init__(self, program: BinaryIO) -> None:
        self.seek, self.tell, self._read = program.seek, program.tell, program.read

    def read(self, size: int = -1) -> bytes:
        chunk = self._read(size)
        _charge(_READ_NS + _READ_BYTE_NS * len(chunk))
        return chunk


class _PricedTrueTypeFont(TrueTypeFont):
    """Takes the place of TrueTypeFont in pdffont of pdfminer.six 20260107, whose cmap parse of
    an embedded font program runs each time a CID font with no ToUnicode map is built. Format 12
    names a range of up to four billion codes in 12 bytes, and format 4 up to 65,536 codes in each
    of 32,767 segments. Every other format reads its entries from the data, but subtables and
    subheaders can point at the same bytes, so each adds many times what the data holds. Each
    entry pays as it is added (5-B2), and each read of the program pays too (5-B review)."""

    def __init__(self, name: str, fp: BinaryIO) -> None:
        super().__init__(name, _PricedReads(fp))  # type: ignore[arg-type]

    parse_cmap_format_0 = _priced_entries(TrueTypeFont.parse_cmap_format_0)
    parse_cmap_format_2 = _priced_entries(TrueTypeFont.parse_cmap_format_2)
    parse_cmap_format_4 = _priced_entries(TrueTypeFont.parse_cmap_format_4)
    parse_cmap_format_6 = _priced_entries(TrueTypeFont.parse_cmap_format_6)
    parse_cmap_format_10 = _priced_entries(TrueTypeFont.parse_cmap_format_10)
    parse_cmap_format_12 = _priced_entries(TrueTypeFont.parse_cmap_format_12)


pdffont.TrueTypeFont = _PricedTrueTypeFont  # type: ignore[misc]
_build_font = PDFResourceManager.get_font
_set_up = PDFPageInterpreter.init_resources


def _range_entries(widths: object, size: int) -> int:
    """What get_widths (size 3) or get_widths2 (size 5) of pdfminer.six 20260107 adds for the /W
    or /W2 of a CID font: an entry for each code in a range, and for each width in a list."""
    entries, numbers = 0, []
    items = resolve1(widths)
    for item in items if isinstance(items, list) else ():
        item = resolve1(item) if size == 3 else item  # get_widths2 leaves a reference as it is
        if isinstance(item, list):
            if numbers:
                entries += len(item) // (size - 2)  # a width, or a width and a position pair
                numbers = []
        elif isinstance(item, int | float):
            numbers.append(item)
            if len(numbers) == size:
                if isinstance(numbers[0], int) and isinstance(numbers[1], int):
                    entries += max(numbers[1] - numbers[0] + 1, 0)
                numbers = []
    return entries


def _charge_walk(value: object) -> None:
    """Charges a list or dictionary that pdfminer walks to build a font, and all inside it, each
    level before it is walked. A list held by reference can be named again and again."""
    items = resolve1(value)
    if isinstance(items, dict):
        items = list(items.values())
    if not isinstance(items, list):
        return
    _charge(_ITEM_NS * len(items))
    for item in items:
        if isinstance(item, PSLiteral):
            _charge(_NAME_NS * len(item.name))
        elif isinstance(item, list | dict | PDFObjRef):
            _charge_walk(item)


def _get_font(self: PDFResourceManager, objid: object, spec: Mapping[str, object]) -> PDFFont:
    """Stands in for PDFResourceManager.get_font of pdfminer.six 20260107, which keeps a font it
    built from an indirect object, but builds one given as a direct dictionary again each time
    the resources that hold it are set up. Each build pays before it runs: for the font, for the
    lists it walks, and a CID font for the codes its width ranges name, since
    `[0 2147483647 1000]` is two billion entries (5-B2, 5-B review)."""
    if not (objid and objid in self._cached_fonts):
        _charge(_KEY_NS * len(spec))  # a Type 0 font's descendant is copied for each build
        _charge(_FONT_NS)
        descriptor, encoding = resolve1(spec.get("FontDescriptor")), resolve1(spec.get("Encoding"))
        for walked in (
            spec.get("Widths"),
            spec.get("W"),
            spec.get("W2"),
            spec.get("FontBBox"),
            spec.get("FontMatrix"),
            descriptor.get("FontBBox") if isinstance(descriptor, dict) else None,
            encoding.get("Differences") if isinstance(encoding, dict) else None,
        ):
            _charge_walk(walked)
        _charge(_RANGE_NS * (_range_entries(spec.get("W"), 3) + _range_entries(spec.get("W2"), 5)))
    return _build_font(self, objid, spec)


def _init_resources(self: PDFPageInterpreter, resources: dict[object, object]) -> None:
    """Stands in for PDFPageInterpreter.init_resources of pdfminer.six 20260107, which sets up
    the fonts, colour spaces, procedure sets and XObjects of a page's or a form's resources each
    time it is drawn, and passes over every other key. Those entries and the keys pay before they
    are set up (5-B2, 5-B review)."""
    found = resolve1(resources)
    if isinstance(found, dict):
        _charge(_KEY_NS * len(found))
        walked = (resolve1(found.get(key)) for key in _RESOURCE_KEYS)
        _charge(_RESOURCE_NS * sum(len(v) for v in walked if isinstance(v, dict | list)))
    _set_up(self, resources)


class _PageNode(dict):
    """A page tree node that charges each walk of its keys. A copy stays one, so the node a child
    inherits from does too."""

    def items(self):
        _charge(_KEY_NS * len(self))
        return super().items()

    def copy(self) -> _PageNode:
        return _PageNode(self)


_node_of = pdfpage.dict_value


def _page_node(value: object) -> _PageNode:
    """Stands in for dict_value in pdfpage of pdfminer.six 20260107, which copies a page tree
    node each time one is named, and walks all the keys of a node once for each of its children
    (5-B review)."""
    found = _node_of(value)
    _charge(_KEY_NS * len(found))
    return _PageNode(found)


pdfpage.dict_value = _page_node  # type: ignore[assignment]
_set_page = PDFPage.__init__


def _init_page(
    self: PDFPage, doc: PDFDocument, pageid: object, attrs: object, label: str | None
) -> None:
    """Stands in for PDFPage.__init__ of pdfminer.six 20260107. pdfminer, pdfplumber and this
    parser walk these lists again for every page that names them, and one list can serve all
    hundred, so each page pays for its own (5-B review)."""
    node = dict_value(attrs)
    for key in _PAGE_LISTS:
        value = resolve1(node.get(key))
        if isinstance(value, list):
            _charge(_ITEM_NS * len(value))
    _set_page(self, doc, pageid, attrs, label)


_follow = PDFObjRef.resolve


def _resolve_reference(self: PDFObjRef, default: object = None) -> object:
    """Stands in for PDFObjRef.resolve of pdfminer.six 20260107. resolve1 calls it until it gets
    something that is not a reference, so an object that is a reference to itself looped it for
    ever. A chain longer than _MAX_REFERENCES reads as a missing object (5-B review)."""
    value: object = self
    for _ in range(_MAX_REFERENCES):
        value = _follow(value, default)
        if not isinstance(value, PDFObjRef):
            return value
    return default


def _resolve_flat(value: object) -> object:
    """Stands in for resolve_all in pdfplumber.page of pdfplumber 0.11, which follows every list
    and reference below a value. Lists that name one another twice make that walk double at each
    level. A page box, its rotation and the numbers of an object are one level deep."""
    value = resolve1(value)
    return [resolve1(item) for item in value] if isinstance(value, list) else value


_hash_password = PDFStandardSecurityHandlerV5._password_hash


def _bounded_password_hash(
    self: PDFStandardSecurityHandlerV5, password: bytes, salt: bytes, vector: bytes | None = None
) -> bytes:
    """Stands in for _password_hash of pdfminer.six 20260107, which hashes the whole /U string,
    64 copies of it a round when the file is revision 6. PDF 2.0 makes /U 48 bytes (5-B review)."""
    return _hash_password(self, password, salt, None if vector is None else vector[:48])


def _fetch_information(value: object) -> object:
    """Stands in for resolve_and_decode in pdfplumber.pdf of pdfplumber 0.11, which pdfplumber
    calls for each value of the document information when it opens a file. Nothing here reads
    them, so a value is only fetched, not decoded. pdfplumber catches what a value raises and
    goes on to the next, which repeats the work that failed: 100 values that each sent the
    parser to the end of a 9 MB file ran to the parse kill. So after one failure the rest stay
    as they are (5-B review)."""
    work = _work.get()
    if work is not None and work.information_failed:
        return value
    try:
        return pdfinternals.resolve(value)
    except Exception:
        if work is not None:
            work.information_failed = True
        raise


PDFStandardSecurityHandlerV5._password_hash = _bounded_password_hash  # type: ignore[method-assign]
PDFPage.__init__ = _init_page  # type: ignore[method-assign]
PDFObjRef.resolve = _resolve_reference  # type: ignore[method-assign]
plumber_page.resolve_all = _resolve_flat
# pdfplumber copies these for every object it hands out, and the file sizes them: an image's colour
# space once per draw, a marked-content id once per glyph. Nothing here reads them (5-B review).
plumber_page.ALL_ATTRS.difference_update(
    {
        "bits",
        "colorspace",
        "imagemask",
        "srcsize",
        "stroking_color",
        "non_stroking_color",
        "mcid",
        "tag",
    }
)
plumber_pdf.resolve_and_decode = _fetch_information
PDFResourceManager.get_font = _get_font  # type: ignore[method-assign]
PDFPageInterpreter.init_resources = _init_resources  # type: ignore[method-assign]


def _has_annotation_text(annots: object, blank: set[int]) -> bool:
    """True when a Widget or FreeText annotation holds text. The layout never sees it (A10).
    blank holds the values already found empty: many annotations can name one long run of spaces,
    which is then scanned once (5-B review)."""
    items = resolve1(annots)
    for item in items if isinstance(items, list) else ():
        annot = resolve1(item)
        if not isinstance(annot, dict):
            continue
        if getattr(resolve1(annot.get("Subtype")), "name", None) not in ("Widget", "FreeText"):
            continue
        for key in ("Contents", "V"):
            value = resolve1(annot.get(key))
            if isinstance(value, bytes | str) and id(value) not in blank:
                if value.strip():
                    return True
                blank.add(id(value))
    return False


def _page(page: Page) -> _Page:
    work = _work.get()
    if work is not None:  # every operator and glyph of the page runs inside this call
        work.page_start = work.operators
        work.page_glyph_start = work.glyphs
    width, height = float(page.width), float(page.height)
    covered = sum(
        max(0.0, min(image["x1"], width) - max(image["x0"], 0.0))
        * max(0.0, min(image["bottom"], height) - max(image["top"], 0.0))
        for image in page.images
    )
    return _Page(
        width,
        height,
        [
            _Box(w["text"], float(w["x0"]), float(w["x1"]), float(w["top"]), float(w["bottom"]))
            # expand_ligatures=False keeps U+FB01 as one character (A6)
            for w in page.extract_words(expand_ligatures=False)
            if w["text"]
        ],
        min(1.0, covered / (width * height)) if width * height > 0 else 0.0,
    )


def _read(data: bytes) -> tuple[list[_Page], bool]:
    """Returns the pages, and whether any annotation holds text. The only place library errors
    are caught. The page count and the content budget are settled before any text is read, and
    every stream decoded on the way spends from one decode budget (5-B1)."""
    budget = _decode_left.set(MAX_DECODED_BYTES)
    work = _Work()
    counting = _work.set(work)
    try:
        pdf = pdfplumber.open(io.BytesIO(data[max(pdf_start(data), 0) :]))
        sources = list(islice(PDFPage.create_pages(pdf.doc), MAX_PDF_PAGES + 1))
        if len(sources) > MAX_PDF_PAGES:
            raise ParseError(ErrorCode.TOO_MANY_PAGES)
        _check_budget(sources)
        pages: list[_Page] = []
        length = -1  # source_text holds at least this: each word's ink and a break between (5-B3)
        for page in pdf.pages:
            pages.append(_page(page))
            # Drops the layout, so one page is held at a time. pdf.close() is never called: it
            # builds every page first, and the stream is ours and needs no closing.
            page.close()
            length += sum(_inked(word.text) + 1 for word in pages[-1].words)
            if length > MAX_TEXT_CHARS:
                raise ParseError(ErrorCode.TOO_MUCH_TEXT)
        blank: set[int] = set()
        read = (pages, any(_has_annotation_text(p.page_obj.annots, blank) for p in pdf.pages))
        # pdfplumber drops any error it meets while it reads the document information, so a
        # budget spent there raises nothing until here. The priced work stays over its limit
        # once it is, so a later charge would raise again, but the file need not make one.
        if (_decode_left.get() or 0) < 0 or work.nanoseconds > MAX_PRICED_NANOSECONDS:
            raise ParseError(ErrorCode.TOO_MUCH_TEXT)
        return read
    except PdfminerException as error:
        wrapped = error.args[0] if error.args else None
        # pdfplumber wraps a refused allocation too, which the parse child must still see
        if isinstance(wrapped, MemoryError):
            raise MemoryError from None
        if isinstance(wrapped, ParseError):  # the decode budget, spent inside pdfplumber
            raise wrapped from None
        if isinstance(wrapped, PDFPasswordIncorrect):
            raise ParseError(ErrorCode.ENCRYPTED_PDF) from None
        raise ParseError(ErrorCode.MALFORMED_FILE) from None
    except _LIBRARY_ERRORS:
        raise ParseError(ErrorCode.MALFORMED_FILE) from None
    finally:
        _work.reset(counting)
        _decode_left.reset(budget)


def _group(words: list[_Box], tolerance: float) -> list[list[_Box]]:
    """Clusters words into rows by `top`, from the first word of each row."""
    rows: list[list[_Box]] = []
    for word in sorted(words, key=lambda w: (w.top, w.x0)):
        if rows and word.top - rows[-1][0].top <= tolerance:
            rows[-1].append(word)
        else:
            rows.append([word])
    return rows


def _line(words: list[_Box]) -> _Box:
    ordered = sorted(words, key=lambda w: w.x0)
    return _Box(
        " ".join(w.text for w in ordered),
        min(w.x0 for w in words),
        max(w.x1 for w in words),
        min(w.top for w in words),
        max(w.bottom for w in words),
    )


def _gutters(rows: list[list[_Box]]) -> list[float]:
    """Returns the right edge of every gutter: a strip of at least GUTTER_MIN_WIDTH points that
    at most GUTTER_MAX_ROW_SHARE of the rows touch and that has text on both sides."""
    deltas: dict[float, int] = {}
    ordered_rows = [sorted(row, key=lambda w: w.x0) for row in rows]
    for row in ordered_rows:
        spans: list[list[float]] = []
        for word in row:
            if spans and word.x0 <= spans[-1][1]:
                spans[-1][1] = max(spans[-1][1], word.x1)
            else:
                spans.append([word.x0, word.x1])
        for start, end in spans:
            deltas[start] = deltas.get(start, 0) + 1
            deltas[end] = deltas.get(end, 0) - 1
    limit = GUTTER_MAX_ROW_SHARE * len(rows)
    xs = sorted(deltas)
    runs: list[list[float]] = []
    open_run = False
    count = 0
    for x, following in pairwise(xs):
        count += deltas[x]
        if count > limit:
            open_run = False
        elif open_run:
            runs[-1][1] = following
        else:
            runs.append([x, following])
            open_run = True
    edges = [end for start, end in runs if end - start >= GUTTER_MIN_WIDTH]
    # A row reads as "columns" at an edge (see _sides) when the split falls in one of its gaps of
    # GUTTER_MIN_WIDTH or more and no word on the left reaches the edge. Each such gap holds a
    # range of edges, so the rows are counted per edge with a difference array and not by testing
    # every row at every edge. `splits` is each edge as _sides compares it, so ties come out alike.
    splits = [edge - EDGE_TOLERANCE for edge in edges]
    rows_at = [0] * (len(edges) + 1)
    for row in ordered_rows:
        reach = list(accumulate((w.x1 for w in row), max))
        for k in range(1, len(row)):
            if row[k].x0 - reach[k - 1] < GUTTER_MIN_WIDTH:
                continue
            first = max(bisect_right(splits, row[k - 1].x0), bisect_left(edges, reach[k - 1]))
            last = bisect_right(splits, row[k].x0)
            if first < last:
                rows_at[first] += 1
                rows_at[last] -= 1
    counts = accumulate(rows_at)  # one longer than edges, for the closing decrement
    return [e for e, n in zip(edges, counts, strict=False) if n >= MIN_ROWS_AROUND_GUTTER]


def _sides(row: list[_Box], edge: float) -> tuple[list[_Box], list[_Box], str]:
    """Splits a row at a gutter's right edge. The third item is "crossing" when the row reads
    across the gutter, "columns" when words sit on both sides of a gap, otherwise "one"."""
    left = [w for w in row if w.x0 < edge - EDGE_TOLERANCE]
    right = [w for w in row if w.x0 >= edge - EDGE_TOLERANCE]
    spans = any(w.x1 > edge for w in left)
    if left and right:
        gap = min(w.x0 for w in right) - max(w.x1 for w in left)
        return left, right, "crossing" if spans or gap < GUTTER_MIN_WIDTH else "columns"
    return left, right, "crossing" if spans else "one"


def _two_columns(
    rows: list[list[_Box]], edge: float, tolerance: float
) -> tuple[list[list[_Box]], bool]:
    """Orders a two-column page as bands: lines that cross the gutter stand alone, and every
    run of column rows gives the left column then the right. The flag is True when a crossing
    run sits between two column runs, because then the reading order is a guess."""
    split = [(row, *_sides(row, edge)) for row in rows]
    streams: list[list[_Box]] = []
    crossing_runs: list[bool] = []
    for crossing, group in groupby(split, key=lambda item: item[3] == "crossing"):
        run = list(group)
        crossing_runs.append(crossing)
        if crossing:
            streams.append([_line(row) for row, *_ in run])
        else:
            left = list(chain.from_iterable(item[1] for item in run))
            right = list(chain.from_iterable(item[2] for item in run))
            streams += [
                [_line(g) for g in _group(side, tolerance)] for side in (left, right) if side
            ]
    return streams, any(crossing_runs[1:-1])


def _streams(
    words: list[_Box], width: float, tolerance: float
) -> tuple[list[list[_Box]], WarningCode | None]:
    rows = _group(words, tolerance)
    edges = _gutters(rows)
    if len(edges) > 1:
        # Ceiling: three or more columns keep row order, so a real 3-column article reads
        # across. Tables are the common case and read right that way.
        return [[_line(row) for row in rows]], WarningCode.MORE_THAN_TWO_COLUMNS
    if len(edges) == 1 and GUTTER_ZONE[0] * width <= edges[0] <= GUTTER_ZONE[1] * width:
        streams, uncertain = _two_columns(rows, edges[0], tolerance)
        return streams, WarningCode.COLUMN_ORDER_UNCERTAIN if uncertain else None
    return [[_line(row) for row in rows]], None


def _blocks(streams: list[list[_Box]], char_width: float) -> list[list[_Box]]:
    """Splits each stream of lines into blocks (A7). A line starts a block when the pitch from
    the line above exceeds PITCH_SPLIT_RATIO times the page's median pitch, when it begins with
    a list item marker (2-0D), or when it returns to the stream's left edge from an indent. The
    return counts only for a paragraph that began at the edge (a hanging indent), because a
    first-line indent also returns to the edge on its second line and that is no new paragraph.
    The first block of a stream always counts, since it may open on the tail of a paragraph from
    the page before. The opener is the line that began the paragraph. A numbering token, a gap
    or a return to the edge renews it, as in 1.1.0. An item marker cuts and leaves it alone, so a
    paragraph that returns to the edge after indented items still starts a block."""
    pitches = [b.top - a.top for stream in streams for a, b in pairwise(stream)]
    limit = PITCH_SPLIT_RATIO * statistics.median(pitches) if pitches else float("inf")
    indent = INDENT_CHARS * char_width
    blocks: list[list[_Box]] = []
    for stream in streams:
        edge = min(line.x0 for line in stream)
        blocks.append([stream[0]])
        opener = stream[0]
        for above, line in pairwise(stream):
            marker = _marker(line.text)
            renews = (
                line.top - above.top > limit
                or marker == "numbering"
                or (
                    line.x0 - edge <= indent < above.x0 - edge
                    and (opener is stream[0] or opener.x0 - edge <= indent)
                )
            )
            if renews:
                opener = line
            if renews or marker:
                blocks.append([line])
            else:
                blocks[-1].append(line)
    return blocks


def _unmapped_share(words: list[_Box]) -> float:
    """The share of a page's glyphs that have no text mapping. Each (cid:N) token is one glyph,
    however many characters it takes, so it is swapped for one character before counting."""
    glyphs = unmapped = 0
    for word in words:
        plain, found = _UNMAPPED.subn("x", word.text)
        glyphs += len(plain)
        unmapped += found
    return unmapped / glyphs if glyphs else 0.0


def _split(page: _Page) -> tuple[list[_Box], list[_Box], list[_Box], float]:
    """Splits a page's words by their vertical middle into the top margin, the body and the
    bottom margin (A9). A page number that is the page's first or last row counts as margin
    wherever it sits. The margins come back as lines and the body as words. The last item is
    the row tolerance, which every word on the page sets."""
    if not page.words:
        return [], [], [], 0.0
    tolerance = statistics.median(w.bottom - w.top for w in page.words) / 2
    edge = MARGIN_SHARE * page.height
    top: list[_Box] = []
    body: list[_Box] = []
    bottom: list[_Box] = []
    for word in page.words:
        middle = (word.top + word.bottom) / 2
        (top if middle < edge else bottom if middle > page.height - edge else body).append(word)
    # A page whose text stops half way down has its number mid-page, and on a two-column page
    # that number would join the left column and be read before the right one. The last row is
    # tried first, so a page that holds only a number gets a footer.
    rows = _group(page.words, tolerance)
    for row, zone in ((rows[-1], bottom), (rows[0], top)):
        in_body = {id(w) for w in body}
        if _PAGE_NUMBER.fullmatch(_line(row).text) and all(id(w) in in_body for w in row):
            taken = {id(w) for w in row}
            body = [w for w in body if id(w) not in taken]
            zone += row
    return (
        [_line(row) for row in _group(top, tolerance)],
        body,
        [_line(row) for row in _group(bottom, tolerance)],
        tolerance,
    )


def _key(text: str) -> str:
    """A margin line as the repetition rule compares it: lowercase, digits as #, spaces folded.
    Used for comparison only, never written back."""
    return " ".join(re.sub(r"\d", "#", text.lower()).split())


def _repeated(headers: list[list[_Box]], footers: list[list[_Box]]) -> set[tuple[str, str]]:
    """The (zone, key) pairs that recur on at least MIN_REPEATS pages and on at least half of
    all pages (A9)."""
    found: dict[tuple[str, str], set[int]] = {}
    for zone, per_page in (("header", headers), ("footer", footers)):
        for number, lines in enumerate(per_page):
            for line in lines:
                found.setdefault((zone, _key(line.text)), set()).add(number)
    needed = max(MIN_REPEATS, (len(headers) + 1) // 2)
    return {pair for pair, numbers in found.items() if len(numbers) >= needed}


def _kind(
    zone: Literal["header", "footer"], line: _Box, repeated: set[tuple[str, str]]
) -> BlockKind:
    if _PAGE_NUMBER.fullmatch(line.text) or (zone, _key(line.text)) in repeated:
        return zone
    return "text"


def parse_pdf(data: bytes) -> ParsedDocument:
    pages, annotated = _read(data)
    # Everything below works on plain data and sits outside the try in _read. The assembler
    # raises ValueError for an empty block, a caller bug that A1's catch tuple must not hide.
    split = [_split(page) for page in pages]
    repeated = _repeated([header for header, *_ in split], [footer for _, _, footer, _ in split])
    warnings: list[ParseWarning] = []
    scanned: list[int] = []
    content = 0  # pages that hold text or an image
    partial = annotated
    assembler = TextAssembler()
    for number, (page, (header, body, footer, tolerance)) in enumerate(
        zip(pages, split, strict=True), start=1
    ):
        assembler.new_page()
        if page.words or page.image_share:
            content += 1
        else:
            warnings.append(ParseWarning(WarningCode.BLANK_PAGE, page=number))
        if page.image_share > IMAGE_DOMINANT:
            chars = sum(len(w.text) for w in body)
            if chars < SCANNED_MAX_CHARS:
                scanned.append(number)
                warnings.append(ParseWarning(WarningCode.PARTIALLY_SCANNED_PDF, page=number))
            elif chars < PARTIAL_MAX_CHARS:
                partial = True
        if _unmapped_share(page.words) > UNMAPPED_MAX_SHARE:
            partial = True
            warnings.append(ParseWarning(WarningCode.UNMAPPED_GLYPHS, page=number))
        # Each margin candidate gets a block of its own, so decoration never fuses into text.
        groups: list[tuple[BlockKind, list[_Box]]] = [
            (_kind("header", line, repeated), [line]) for line in header
        ]
        if body:
            streams, warning = _streams(body, page.width, tolerance)
            if warning:
                warnings.append(ParseWarning(warning, page=number))
            char_width = statistics.median((w.x1 - w.x0) / len(w.text) for w in page.words)
            groups += [("text", lines) for lines in _blocks(streams, char_width)]
        groups += [(_kind("footer", line, repeated), [line]) for line in footer]
        for index, (kind, lines) in enumerate(groups, start=1):
            assembler.add_block(
                [line.text for line in lines],
                kind=kind,
                page=number,
                bbox=(
                    min(line.x0 for line in lines),
                    min(line.top for line in lines),
                    max(line.x1 for line in lines),
                    max(line.bottom for line in lines),
                ),
                locator={"page": number, "block": index},
            )
    if scanned and len(scanned) == content:
        raise ParseError(ErrorCode.SCANNED_PDF)
    return assembler.build(
        media_type="application/pdf",
        page_count=len(pages),
        warnings=warnings,
        partial=partial or bool(scanned),
        unreadable_pages=scanned,
    )
