from __future__ import annotations

from enum import StrEnum

MAX_INPUT_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 100
MAX_TEXT_CHARS = 500_000  # code points of source_text, separators included
MAX_ARCHIVE_BYTES = 100 * 1024 * 1024  # total uncompressed size of a DOCX archive
MAX_DECODED_CONTENT_BYTES = 8 * 1024 * 1024  # PDF page content and Form XObjects, after Flate
# Every stream one PDF decodes, through every filter (5-B1): 7.85 times the most a real file
# in data/ decodes, 3,206,448 bytes.
MAX_DECODED_BYTES = 24 * 1024 * 1024
# What the interpreter may run for one PDF (5-B2), against the most a real file in data/ runs.
# Operators run from a content stream that ran before (a form drawn again, content shared by
# pages): 24.2 times the real maximum, 1,032. Kept under the page limit, so a single page that
# repeats a form meets this one first, and under 3 s for the file whose pages each run 30,000
# operators from one shared stream (BuildLog 5-B2).
MAX_REPLAYED_OPERATORS = 25_000
# Operators run for one page, forms included: 4 times the densest real page, 12,304.
MAX_PAGE_OPERATORS = 49_216
# Every operator run, as a backstop: the densest real page times 100 pages, 3.56 times the most
# one real file runs, 345,152.
MAX_OPERATORS = 1_230_400
# Do operators, each drawing a form or an image: 15 times the real maximum, 133.
MAX_DRAWS = 2_000
# The rest of pdfminer's Python work (object streams, Unicode maps, font programs and width
# ranges, fonts built, resources set up and content streams opened at each draw), priced in
# nanoseconds from the slowest input found for each kind of work: 3.83 times the most a real file
# in data/ costs, 652,382,092.
MAX_PRICED_NANOSECONDS = 2_500_000_000
# Glyphs, counted as the interpreter draws them (5-B3). The text of a glyph that is not
# whitespace reaches source_text, so a file stops once that passes MAX_TEXT_CHARS. Spaces and
# glyphs with no text add none, so every glyph also counts here: 5.8 times the most a real file in
# data/ draws, 172,994.
MAX_GLYPHS = 1_000_000
# Glyphs one page draws: 14.8 times the densest real page, 6,739. A page is laid out as a whole,
# so this bounds the time and memory of one.
MAX_PAGE_GLYPHS = 100_000
MAX_DOCX_PARAGRAPHS = 100_000  # w:p read from every part of a DOCX, empty ones included
# All the XML of one DOCX together (5-B3): 18.7 times the most a real file in data/ holds, 898,646
# bytes. python-docx builds the whole tree of a part before any of its text can be counted.
MAX_DOCX_XML_BYTES = 16 * 1024 * 1024
# Members of one DOCX package (5-B review): 27 times the most a real file in data/ holds, 37.
# python-docx searches a list of the parts it has seen for every relationship it follows, so its
# time grows with parts times relationships.
MAX_DOCX_MEMBERS = 1_000


class ErrorCode(StrEnum):
    UNSUPPORTED_TYPE = "UNSUPPORTED_TYPE"
    EMPTY_FILE = "EMPTY_FILE"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    MALFORMED_FILE = "MALFORMED_FILE"
    ENCRYPTED_PDF = "ENCRYPTED_PDF"
    SCANNED_PDF = "SCANNED_PDF"
    TOO_MANY_PAGES = "TOO_MANY_PAGES"
    TOO_MUCH_TEXT = "TOO_MUCH_TEXT"
    ARCHIVE_TOO_LARGE = "ARCHIVE_TOO_LARGE"
    ARCHIVE_UNSAFE = "ARCHIVE_UNSAFE"
    TRACKED_CHANGES_PRESENT = "TRACKED_CHANGES_PRESENT"
    NO_TEXT_FOUND = "NO_TEXT_FOUND"


class WarningCode(StrEnum):
    COLUMN_ORDER_UNCERTAIN = "COLUMN_ORDER_UNCERTAIN"
    MORE_THAN_TWO_COLUMNS = "MORE_THAN_TWO_COLUMNS"
    BLANK_PAGE = "BLANK_PAGE"
    NUMBERING_AMBIGUOUS = "NUMBERING_AMBIGUOUS"
    NUMBERING_NOT_RENDERED = "NUMBERING_NOT_RENDERED"
    TEXT_BOX_CONTENT = "TEXT_BOX_CONTENT"
    EMBEDDED_OBJECT = "EMBEDDED_OBJECT"
    UNSUPPORTED_DOCX_FEATURE = "UNSUPPORTED_DOCX_FEATURE"
    # A warning, not an error: an executed contract often ends in a scanned signature page.
    PARTIALLY_SCANNED_PDF = "PARTIALLY_SCANNED_PDF"
    # A font with no text mapping: pdfminer writes each such glyph as (cid:N).
    UNMAPPED_GLYPHS = "UNMAPPED_GLYPHS"


class ParseError(Exception):
    """Rejects the whole file. The message is the code alone, so no document text can leak."""

    def __init__(self, code: ErrorCode) -> None:
        super().__init__(code)
        self.code = code
