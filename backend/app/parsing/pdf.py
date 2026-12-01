from __future__ import annotations

import io
import logging
import re
import statistics
import zlib
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from itertools import accumulate, chain, groupby, islice, pairwise
from typing import Literal

import pdfplumber
from pdfminer.ascii85 import ascii85decode, asciihexdecode
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfminer.pdfexceptions import PDFNotImplementedError
from pdfminer.pdfpage import PDFPage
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
    PDFStream,
    int_value,
    resolve1,
)
from pdfminer.psexceptions import PSException
from pdfminer.utils import apply_png_predictor, apply_tiff_predictor
from pdfplumber.page import Page
from pdfplumber.utils.exceptions import MalformedPDFException, PdfminerException

from app.parsing.assemble import TextAssembler
from app.parsing.detect import pdf_start
from app.parsing.errors import (
    MAX_DECODED_BYTES,
    MAX_DECODED_CONTENT_BYTES,
    MAX_PDF_PAGES,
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

# 5-B1: a filter stage written in pure Python (LZW, RunLength, ASCII85 and the predictors) pays
# this many budget bytes for each byte it reads, before it runs, so it reads 1.5 MiB at most.
# The slowest, LZW on clear codes, takes 0.5 s a MiB, so no stage runs much past 0.75 s.
_PYTHON_COST = 16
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
            decode = ascii85decode if names.pop(0) in LITERALS_ASCII85_DECODE else asciihexdecode
            data = decode(data)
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
        for item in xobjects.values() if isinstance(xobjects, dict) else ():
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
    _spend(_PYTHON_COST * len(data))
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
    _spend(_PYTHON_COST * len(data))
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
    builds a list of Columns entries, so the step pays for both before it runs."""
    predictor = int_value(params["Predictor"])
    if predictor == 1:
        return data
    colors = int_value(params.get("Colors", 1))
    columns = int_value(params.get("Columns", 1))
    bits = int_value(params.get("BitsPerComponent", 8))
    _spend(_PYTHON_COST * (len(data) + max(columns, 0)))
    if predictor == 2:
        return apply_tiff_predictor(colors, columns, bits, data)
    if predictor >= 10:
        return apply_png_predictor(predictor, colors, columns, bits, data)
    raise PDFNotImplementedError


def _decode(self: PDFStream) -> None:
    """Stands in for PDFStream.decode of pdfminer.six 20260107, the pinned version, which every
    stream pdfminer reads passes through: page content and forms, object and cross-reference
    streams, fonts and CMaps. It keeps pdfminer's filters, their order and their output, and
    puts every stage under the file's decode budget (5-B1). A CCITT fax image stays as stored,
    as pdfminer leaves the other image codecs: the parser never reads an image, and pdfminer's
    fax decoder took 128 s over 200 bytes."""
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
            _spend(_PYTHON_COST * len(data))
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


def _has_annotation_text(annots: object) -> bool:
    """True when a Widget or FreeText annotation holds text. The layout never sees it (A10)."""
    items = resolve1(annots)
    for item in items if isinstance(items, list) else ():
        annot = resolve1(item)
        if not isinstance(annot, dict):
            continue
        if getattr(resolve1(annot.get("Subtype")), "name", None) not in ("Widget", "FreeText"):
            continue
        for key in ("Contents", "V"):
            value = resolve1(annot.get(key))
            if isinstance(value, bytes | str) and value.strip():
                return True
    return False


def _page(page: Page) -> _Page:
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
    try:
        pdf = pdfplumber.open(io.BytesIO(data[max(pdf_start(data), 0) :]))
        sources = list(islice(PDFPage.create_pages(pdf.doc), MAX_PDF_PAGES + 1))
        if len(sources) > MAX_PDF_PAGES:
            raise ParseError(ErrorCode.TOO_MANY_PAGES)
        _check_budget(sources)
        pages = pdf.pages
        read = (
            [_page(p) for p in pages],
            any(_has_annotation_text(p.page_obj.annots) for p in pages),
        )
        # Closed on success only, to drop the layout pdfplumber keeps for each page. close()
        # builds every page first, so after an error it would read again what was refused (a
        # 120,000-page file took 22 s to be refused). The stream is ours and needs no closing.
        pdf.close()
        # pdfplumber drops any error it meets while it reads the document information, so a
        # budget spent there raises nothing until here.
        if (_decode_left.get() or 0) < 0:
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
