# Parser Contract

The exact output of the parser, for the analysis core and the annotation tool. This file replaces every earlier contract message. If it disagrees with one of them, this file is right.

`parser_version` is `2.0.0`, set by the rule in section 2.1. Code: `backend/app/parsing/`. The machine form of the output is `docs/app/parser_output.schema.json`, and a test keeps it equal to `app/parsing/schema.py`.

## 1. How to read this file

Entry point: `parse_document(data: bytes) -> ParsedDocument`. It either returns a document or raises `ParseError`, whose `code` is one of the error codes in section 9. A rejected file returns no document. A refused allocation is not a file error. It leaves as `MemoryError`, even when pdfplumber wraps it, and the API's parse child reports it as `PARSE_MEMORY_LIMIT` (5-A2). **new**

The **Since** column and the tags in the text compare each item with the first message (30 September, nine points) and with the original spec it refined (`Architecture.md` section 4 and the Phase 1 handoff). Every item tagged `refined` or `new` is a change since the first message.

| Tag | Meaning |
|---|---|
| same | Stated in the first message or the original spec, and not changed since |
| refined | Stated there, and since made more exact or changed |
| new | Not stated before |

Where the first message's nine points went:

| Point | Topic | Now in |
|---|---|---|
| 1 | Normalisation and the two PDF exceptions | 3.3 |
| 2 | Decorations and page numbers | 5 |
| 3 | `coverage.partial` | 6 |
| 4 | 8 MiB decode budget, `TOO_MUCH_TEXT` | 9 and 11 |
| 5 | Tracked changes | 9 |
| 6 | DOCX wrappers and text boxes | 3.4, 4.3 and 10 |
| 7 | DOCX locators | 4.3 |
| 8 | Structure levels | 7 |
| 9 | Node ranges across page breaks | 7.2 |

Party nodes and `name_span` (section 8) are built, as 1.3.0.

## 2. The document

```python
@dataclass(frozen=True, slots=True)
class ParsedDocument:
    source_text: str
    text_sha256: str          # sha256 of source_text.encode("utf-8"), lowercase hex
    parser_version: str       # "2.0.0"
    media_type: str           # "application/pdf" or the DOCX type below
    page_count: int | None    # None for DOCX
    blocks: tuple[Block, ...]
    nodes: tuple[StructureNode, ...]
    decorations: tuple[tuple[int, int], ...]
    warnings: tuple[ParseWarning, ...]
    coverage: Coverage
```

The DOCX media type is `application/vnd.openxmlformats-officedocument.wordprocessingml.document`.

| Field | Meaning | Since |
|---|---|---|
| `source_text` | The one canonical text. Every offset points into it | same |
| `blocks` | Every text block in reading order (section 4) | same |
| `nodes` | The clause tree (section 7). Built after the blocks, from them alone | same |
| `decorations` | `[start, end]` of every header and footer block (section 5) | same |
| `warnings` | What the parser had to guess or could not read (section 10). Reader warnings first, then structure warnings | refined |
| `coverage` | Section 6 | same |

JSON form: `to_json` in `app/parsing/schema.py` turns a document into plain data with the same field names. Tuples become arrays and `bbox` is an array of four numbers or `null`. The command line `python -m app.scripts.parse_file FILE [--text] [--summary]` prints it. By default it leaves out `source_text`, `blocks[].text` and `nodes[].text`. It also leaves out every block's `locator.list_label` and sets the `label` of every `definition` node to `null`, because both hold words from the file (a numbering level can say anything, and a defined term is often a party or product name). The other node labels (`1.1`, `(a)`, `ARTICLE I`) follow a fixed grammar and stay. A result can then be shared without the contract. `--text` keeps all of it, and `to_json(doc, text=False)` does the same as the default. A party node keeps its `name_span` in both forms (section 8). A file over 10 MiB is refused with `FILE_TOO_LARGE` before it is read. A rejected file prints its code to stderr and exits with status 2. Every offset is present either way. **new**

`from_json` in the same module is the way back. It rebuilds a `ParsedDocument` from the full form, and `to_json(from_json(x)) == x` holds for every fixture and for every file of the real-file smoke set on a machine that has it. It raises `ValueError` when `text_sha256` is not the hash of `source_text`, and for the text-free form, which has no text to rebuild. The message holds no document text. The API's parse child sends the full form over a pipe, and the API process rebuilds the document with `from_json` (Phase 2, part 2-C). **new**

### 2.1 Versioning

`parser_version` is `major.minor.patch`. Every `ParsedDocument` carries the version of the code that made it. **new**

| Bump | When |
|---|---|
| Major | An existing field, an offset or `source_text` breaks: the same file gives other text or other offsets, or a field changes meaning or type, or disappears |
| Minor | A new field, a new enum value (error code, warning code, block kind or node kind), or a behaviour fix that breaks none of the above |
| Patch | The output does not change: a refactor, a speed-up, a test or a doc fix |

A fix that moves `source_text` or an offset is major, whatever its reason, because every stored offset is a code point into the old text. `text_sha256` says whether stored offsets still fit: the same hash is the same text. A minor or patch release never moves `source_text`, but it can change blocks, nodes and warnings, so re-parse a file to get the new ones.

- **1.0.0**, parts 1-A to 1-F: the contract as first sent.
- **1.1.0**, part 1-R. New: the warning `UNMAPPED_GLYPHS` (sections 6 and 10) and the locator key `list_level` (4.3). Fixed: a Word numeral list under a letter on a deeper level (7.4), and a PDF with bytes in front of its header, which now parses (section 9). New errors for files that used to parse: a DOCX member with another compression method, a PDF stream with two growing filters, more than 100,000 DOCX paragraphs, a DOCTYPE and a bad note id (sections 9 and 11). The text-free form drops `list_label` and definition labels (section 2). `ParsedDocument` and the full form keep both, so that is not a break.
- **1.2.0**, part 2-0D. Fixed: a PDF line that opens with a list item marker now starts a block (7.9). The markers are `a)`, `1)`, `iv)`, `i.`, `A.` and the bullet glyphs, on top of the numbering tokens that already cut. A line that only looks like a marker no longer cuts, whichever kind it is: a section reference that wrapped (`4.2 of ...`), an initial (`A. K. Sharma`) and the number of a wrapped amount. No field, code or kind changes, and `source_text` and every offset are identical to 1.1.0: both separators are `\n`, and a test compares the two releases on every fixture and on the real-file smoke set. Block ids, block locators and block boundaries move, so re-parse a file to get the new ones. Node counts did not move on any of the 25 contracts, and the tree still reads only the labels of 7.3.
- **1.3.0**, part 2-0C. New: the node kind `party` and the field `name_span` on party nodes (section 8). A node of any other kind has no `name_span` key. A numbered party list in the preamble that 1.2.0 read as clause nodes now gives party nodes (8.4), so a document can have fewer clause nodes than at 1.2.0: 1 of the 25 contracts (025), by 1 node. `source_text`, `text_sha256`, the blocks and every offset are identical to 1.2.0, and a test compares the two steps on every fixture and on the real-file smoke set. Node ids can move, because party nodes sit in the order of `start`, so re-parse a file to get the new ones.
- **1.4.0**, part 2-R. Fixed: the party search reads at most the first 20,000 code points of the preamble (8.1). At 1.3.0 the work grew with the square of the preamble: a made-up file of lone `hereinafter called` anchors in front of the first numbered clause took 7.5 s at 5,000 anchors and 37 s at 10,000, so one of 20,000 would pass the 120 s kill of the API's parse child. Only a document whose preamble is longer than 20,000 code points can give other output: a party after that point is no longer found, and one that starts before it ends there. `source_text`, `text_sha256`, the blocks and every offset are identical to 1.3.0, and on the 25 contracts every node is identical too, the 45 party nodes included. A test compares the capped and the uncapped search on every valid fixture. A run against the real 1.3.0 output compared the 25 contracts and the real-file smoke set (`BuildLog.md`, part 2-R).

- **2.0.0**, phase 5-B. Major, because the same file can give other `source_text` (the table above). Some files also get another outcome, because the parser now limits what it decodes, interprets and unpacks (section 11). A file past one of the new limits ends in `TOO_MUCH_TEXT`, and some of those used to parse. A PDF whose cross-reference sections and objects take more than twice its size to parse is `MALFORMED_FILE`. A DOCX zip bomb of XML or of blanks ends in `TOO_MUCH_TEXT` where it ended in `ARCHIVE_TOO_LARGE`. Some crafted files give other output:
  - A DOCX whose footnotes or endnotes part is named by two or more relationships gives its notes once, where it repeated them for each one. This moves `source_text`.
  - A RunLength stream cut short by the end of its data keeps what is there, where it failed before.
  - A fax (`CCITTFaxDecode`) stream stays as stored, so a file that puts page content or a font map behind that filter reads differently.
  - A cross-reference section that names itself as the one before it is read once, so the file parses.
  - A chain of more than 32 references, or one that comes back to itself, reads as a missing object.
  - The password check of an AES-256 file uses the first 48 bytes of `/U`, the length PDF 2.0 gives it.

  No field, code or kind changes. Only a crafted file meets any of these, and none of the real files in `data/` does: all 33 of them give identical text, and the same output as 1.4.0 apart from the version stamp (`BuildLog.md`, 5-B4).

Output stamped `1.0.0` predates 1-R. Re-parse it. Output stamped `1.1.0` to `1.4.0` has the same text and offsets as 2.0.0, apart from the files listed above, and `1.1.0` and `1.2.0` have no party nodes.

Part 2-C added `from_json` (section 2) and changed no output, so the version stayed 1.1.0 until 2-0D.

## 3. Text and offsets

### 3.1 Offsets

| Rule | Since |
|---|---|
| Offsets are Unicode code points into `source_text`, zero-based, `end` exclusive. `source_text[start:end]` is the text of any block, node or decoration | same |
| `text_sha256` is the SHA-256 of `source_text` encoded as UTF-8 | same |
| `source_text` has at most 500,000 code points, separators included | same |
| A lone surrogate makes the file `MALFORMED_FILE`, because the text cannot be hashed | new |

The assembler assigns offsets while it appends text and never searches for them afterwards. A browser consumer converts code points to UTF-16 itself.

### 3.2 Separators

| Between | Separator | Since |
|---|---|---|
| Lines inside a block | `\n` | same |
| Blocks | `\n` | same |
| A block and the first block of a later page (PDF) | `\n\n` | same |

A page that holds no block leaves no mark, so two empty pages do not add `\n\n` twice and a blank page adds none. A DOCX has no pages and no `\n\n`. Page boundaries are in `Block.page`, not in the text. **new**

Before a line is appended, trailing spaces and tabs are removed, and CRLF and CR become LF. No other character is touched: form feed, U+2028 and the like stay. **same**

### 3.3 No normalisation

Nothing is normalised: no NFC or NFKC, no dehyphenation (`agree-` then a newline then `ment` stays that way), no ligature expansion (U+FB01 stays one character), and smart quotes arrive as they are. If the core normalises, it maps its offsets back to this text. **same**

The readers change the text in three ways, and in no others:

| Effect | Since |
|---|---|
| PDF: a run of spaces becomes one space | same |
| PDF: U+00A0 arrives as U+0020 | same |
| DOCX: `w:noBreakHyphen` arrives as ASCII `-` | new |

DOCX keeps U+00A0 and runs of spaces. **same**

### 3.4 What the DOCX reader puts in the text

| Source | Becomes | Since |
|---|---|---|
| `w:t` | its text | same |
| `w:tab`, `w:ptab` | `\t` | new |
| `w:cr`, and `w:br` of type text wrapping | `\n` | new |
| `w:br` of type page or column | nothing, so the words on either side fuse | new |
| A field's result | its text. The field instruction (`w:instrText`) is not read | new |
| Text inside `sdt`, `smartTag`, `fldSimple`, `customXml` and `hyperlink` | its text, in document order | refined |
| Text inside a text box (outside `mc:Fallback`) | blocks right after the anchor paragraph (4.3) | refined |
| A paragraph with no text, or only white space | no block. It still counts in `paragraph` numbers | new |
| A Word list label (`1.`, `(a)`) | not in the text. It is in the block's `list_label` | new |
| Tracked changes in any part | the file is rejected (section 9) | same |

## 4. Blocks

```python
@dataclass(frozen=True, slots=True)
class Block:
    id: str                    # "b0001", "b0002" ... in reading order
    kind: str                  # text, table_cell, header, footer, footnote
    start: int
    end: int
    text: str                  # source_text[start:end]
    page: int | None           # 1-based for PDF, None for DOCX
    bbox: tuple[float, float, float, float] | None   # PDF only
    locator: Mapping[str, int | str]
```

Blocks come in increasing `start` order and never overlap. The text between two blocks is a separator and nothing else. A block is never empty.

### 4.1 Kinds

| Kind | Where | Since |
|---|---|---|
| `text` | PDF body text, DOCX body paragraph, text box paragraph in the body | same |
| `table_cell` | DOCX body table cell | same |
| `header`, `footer` | PDF margin line that is decoration. DOCX header and footer parts, tables and text boxes inside them included | refined |
| `footnote` | DOCX footnote and endnote paragraphs | same |

A PDF margin line that is not decoration has kind `text`.

### 4.2 Order

PDF, per page: the top margin lines (each its own block), the body blocks in reading order, then the bottom margin lines. One gutter gives bands: lines that cross it stand alone, and each run of column rows reads the left column and then the right. Two or more gutters keep row order. **new**

DOCX: the body in document order (tables row by row and cell by cell, a text box right after its anchor paragraph), then for each section its headers (default, first, even) and footers, then footnotes, then endnotes. **refined**

### 4.3 Locators and boxes

Every number is 1-based. `bbox` is `(x0, top, x1, bottom)` in points from the top left of the page. DOCX blocks have `page` and `bbox` set to `None`.

| Block | Locator | Since |
|---|---|---|
| PDF | `{"page": n, "block": i}`. `i` counts blocks within the page, margin lines included | refined |
| DOCX body paragraph | `{"part": "document", "paragraph": i}`. `i` counts every body-level paragraph, empty ones included | refined |
| DOCX text box paragraph | `{"part": "document", "textbox": n, "paragraph": i}`. `n` counts text boxes in preorder (an outer box before the box inside it), `i` the paragraphs of that box | refined |
| DOCX table cell | `{"part": "document", "table": t, "row": r, "cell": c, "segment": k}`. `t` is the preorder index across all tables, nested ones included. `k` counts the blocks of one cell | refined |
| Header or footer | `{"part": "header" or "footer", "section": s, "variant": "default" or "first" or "even", "paragraph": i}`. A table or text box inside adds the keys above, numbered from 1 within that part | refined |
| Footnote or endnote | `{"part": "footnotes" or "endnotes", "id": n, "paragraph": i}`. `n` is the note's `w:id`, a number of up to nine digits. A table or text box inside adds the keys above | refined |

`list_label` **new**: the locator of a numbered DOCX paragraph also holds `"list_label"`, the rendered label as text, such as `1.`, `1.1`, `(a)`, `(ii)` or `ARTICLE I`. The key is absent when the paragraph is not numbered, when its number cannot be worked out, and for bullets and `none` formats. It is never in `source_text`. The structure builder reads it (7.3).

`list_level` **new**: the same locator also holds `"list_level"`, the paragraph's Word level (`w:ilvl`) as an integer from 0 (the top level) to 8. It is present exactly when `list_label` is. A PDF block and a typed list have neither. The structure builder uses it to tell a numeral list from the next letter (7.4). The text-free form keeps it, because it is a number.

Cells and merges **new**:

- A cell is one block of kind `table_cell`, its paragraphs joined with `\n`. An empty cell makes no block.
- A nested table or a text box ends the block. The text after it starts the next block of the same cell, with `segment` one higher. The key `segment` is always present.
- A merged cell is one cell and is not marked.
- A cell block that holds several paragraphs carries no `list_label` and no `list_level`, and the reader raises `NUMBERING_NOT_RENDERED`.

Page parts **refined**: a header or footer part that several sections name is read once. A part whose text equals an earlier part of the same kind is dropped. Only the variants a section names are read. Word's separator and continuation notes are skipped.

## 5. Decorations

`decorations` lists `[start, end]` for every block of kind `header` or `footer`, in block order. The text stays in `source_text`, so offsets never shift. **same**

How to treat them: they are page furniture and not clause text. Mask them when you read the text of a node, a span or a window. A node that spans a page break contains the furniture of that break (7.2). Footnotes are not decorations. **refined**

PDF rules **refined**:

| Rule | Since |
|---|---|
| A line is a candidate when its vertical middle sits in the top or bottom 8 percent of the page | new |
| A page number is also a candidate when it is the first or last row of the page, wherever it sits. This catches a page whose text stops half way down | refined |
| A page-number-shaped candidate is decoration at any page count, a one-page file included. Shapes: `3`, `Page 3`, `Page 3 of 10`, `3/10`, `- 3 -`, one to three digits, a hyphen, en dash or em dash | refined |
| Any other candidate is decoration when the same line (compared in lowercase, each digit read as `#`) recurs in the same zone on at least 3 pages and at least half the pages, rounded up | new |
| A margin line that is neither number-shaped nor repeated keeps kind `text` | new |
| Each candidate is a block of its own, so furniture never fuses with body text | new |

DOCX: header and footer parts are always decoration. Their tables and text boxes are too. **new**

## 6. Coverage and partial

| Field | Meaning | Since |
|---|---|---|
| `pages_total` | PDF page count. None for DOCX | same |
| `pages_with_text` | Pages that hold at least one block, leaving out scanned pages (their only blocks are margin stamps). None for DOCX | new |
| `chars` | `len(source_text)` | same |
| `partial` | True when content may be missing from `source_text` | refined |

`partial` is True when:

| Condition | Warning | Since |
|---|---|---|
| A PDF page is scanned: image-dominant (images cover more than half the page) with fewer than 20 characters outside the margin zones | `PARTIALLY_SCANNED_PDF`, once per such page | refined |
| An image-dominant PDF page has 20 to 199 characters outside the margins (a searchable scan) | none | refined |
| A PDF Widget or FreeText annotation holds non-blank text (`/Contents` or `/V`) | none | refined |
| More than 25 percent of a PDF page's glyphs have no text mapping (10) | `UNMAPPED_GLYPHS`, once per such page | new |
| A DOCX paragraph holds an embedded object (`w:object`) | `EMBEDDED_OBJECT` | refined |
| A DOCX block-level child the reader does not know, `altChunk` included | `UNSUPPORTED_DOCX_FEATURE` | refined |

**Rule for the core:** when `partial` is True, never report "not found" for this file. Report "not checked". Text boxes do not set `partial`, because their text is read.

`partial = False` leaves cases open. Section 12 lists what the parser cannot see and does not mark.

## 7. Structure tree

```python
@dataclass(frozen=True, slots=True)
class StructureNode:
    id: str                 # "n0001", "n0002" ...
    parent_id: str | None
    kind: str               # heading, section, clause, subclause, schedule, definition, table, party
    label: str | None
    level: int              # 1-based
    start: int
    end: int
    text: str               # source_text[start:end]
    name_span: NameSpan | None = None   # party nodes only (section 8)
```

The tree is built from block text and block offsets only. It reads blocks of kind `text` and `table_cell`. A header, footer or footnote block never opens a node and never extends one, and no definition is found in them. **new**

### 7.1 Fields

| Field | Rule | Since |
|---|---|---|
| `id` | Nodes come in order of `start`, then `level`, and the ids follow that order. A container comes before what it holds | same |
| `parent_id` | The node that holds this one, or None. A parent starts no later than its child, ends no earlier, and has a lower `level` | same |
| `kind` | Which label gets which kind is below | new |
| `label` | The label without its trailing full stop: `1`, `1.1`, `(a)`, `(ii)`, `ARTICLE I`, `Section 2.1`, `SCHEDULE 2`. A definition's label is its term without the quotes. An unnumbered heading, a table and a party have None | new |
| `level` | 7.4 | refined |
| `start`, `end` | 7.2 | refined |

Kinds **new**:

| Kind | Given to |
|---|---|
| `section` | A bare decimal label at level 1 (`1.`) |
| `clause` | A bare decimal or letter label at level 2 (`1.1`) |
| `subclause` | A bare decimal, letter or numeral label at level 3 or deeper |
| `heading` | `ARTICLE`, `SECTION` and `CLAUSE` labels, a bare roman heading (`IV.`), and an unnumbered all-capitals line |
| `schedule` | `SCHEDULE`, `ANNEXURE`, `APPENDIX` and `EXHIBIT` followed by a number, a roman numeral or one capital letter |
| `definition` | A quoted defined term (7.7) |
| `table` | A DOCX table (7.8) |
| `party` | A party of the contract, from the preamble (section 8) |

### 7.2 Ranges

A node starts at the start of the block where its label sits, and ends at the end of the last body block it covers. A definition spans its quoted term with both quotes. **refined**

A node that spans a page break holds the header and footer text between its blocks, because those blocks sit between the body blocks. Mask the ranges in `decorations` when you read node text. Header, footer and footnote blocks never extend a node, so the furniture after the last body block is outside it. **same**

### 7.3 Which labels count

A label is read at the start of a block, or from the block's `list_label`, which wins over the typed text. **new**

| Form | Grammar | Since |
|---|---|---|
| Decimal | One to five parts of one to three digits: `1`, `1.1`, `1.1.1`. A full stop may follow. The title may run straight on (`10.Title`) | new |
| Heading word | `ARTICLE`, `SECTION` or `CLAUSE` plus a number or a roman numeral. `ARTICLE` takes a single number or a roman numeral | new |
| Schedule word | `SCHEDULE`, `ANNEXURE`, `APPENDIX` or `EXHIBIT` plus one to three digits, a roman numeral or one capital letter | new |
| Roman heading | `I.`, `IV.` and the like at the start of a block | new |
| Letter | `(a)` to `(z)`, then `(aa)`, `(bb)` and on, as Word numbers them | new |
| Numeral | `(i)`, `(ii)`, `(iv)` and the like | new |

A heading word with a lower case word after it on the same line is running text (`Section 3 of this Agreement`). A typed article, schedule or roman heading counts only when its first line has 80 characters or fewer. **new**

### 7.4 Acceptance and levels

A label becomes a node only when it continues its sequence or starts one. Otherwise it stays body text, so a number in running text, a cross reference or a stray line does not become a clause. **refined**

| Rule | Since |
|---|---|
| A label **continues** when it is one more than the last accepted number in its sequence. Decimals are sequenced by their prefix (`1.` and `2.` together, `1.1` and `1.2` together). Letters and numerals are sequenced by the node they sit under | refined |
| A label **starts** a sequence at 1, `(a)` or `(i)` | refined |
| A restart at 1 replaces a run of 3 or fewer (a party or recital list before the clauses). After a longer run it is body text (a list inside a clause) | new |
| A decimal under an open decimal of the same depth must carry that decimal's number. `2.1` after an open `1.` is body text | new |
| A schedule label clears every sequence, because a schedule numbers from 1 | new |
| A typed number never skips ahead. After `1.` and `2.`, a typed `4.` is body text | new |

Levels **refined**:

| Label | Level |
|---|---|
| Decimal | Its number of parts, plus 1 while a schedule is open |
| `ARTICLE`, roman heading | 1 |
| `SECTION`, `CLAUSE` with a decimal | Its number of parts |
| Schedule word | 1 |
| Letter | One below the nearest open decimal node, else one below the nearest open node that is not a letter or numeral, else 1 |
| Numeral | One below the nearest open letter, else one below the nearest open node that is not a numeral, else 1 |
| Unnumbered all-capitals line | 1. It closes every open node |
| Definition | One below the innermost open node, or below the table it sits in |
| Table | One below the innermost open node |

`(i)`, `(v)`, `(x)`, `(c)`, `(d)`, `(l)` and `(m)` can be a letter or a numeral. `(i)` is a letter when it continues the letters and a numeral when it starts a run under a letter. When both readings continue a sequence it is a letter, and the parser adds `NUMBERING_AMBIGUOUS` once per page. **new**

A Word label settles this with its level. When `(i)` or another label with both readings comes after an open letter that also has a `list_level`, a deeper level makes it a numeral (a numeral list nested under `(h)`), and the same level makes it the next letter. A shallower level, a typed label and every PDF label keep both readings and the rule above. **refined**

### 7.5 Word lists

| Rule | Since |
|---|---|
| A Word label goes through the same grammar as typed text and wins over it | new |
| **A Word list may open a top-level decimal above 1.** Word counts empty numbered paragraphs, and the reader leaves them out of the blocks. Typed numbers still open at 1. Only a top-level decimal may open high: `(c)`, `2.3`, `ARTICLE III` and `SCHEDULE 2` may not | new |
| **A Word label above the last number in its sequence continues it**, whatever its form (1-F). An empty numbered paragraph in the middle of a list leaves a gap in the blocks, and the rest of the list is read. It ranks below a plain continuation and below a start, so `(i)` after `(a)` and `(b)` is still a numeral. A letter does not reach the next width (`(aa)`, `(bb)`) by a gap, because that skips the rest of the alphabet: `(ii)` after `(i)` is not the 35th letter. The gap counts as part of the run | new |

### 7.6 Headings in capitals, titles and contents lines

| Rule | Since |
|---|---|
| **Capitals heading.** A block is an unnumbered heading when it has 80 characters or fewer, at least 3 letters, and every line is at least 60 percent capitals. The test is per line, so a mixed case line with redaction marks under it is not a heading. A heading opens at level 1 and closes every open node | new |
| **Title.** An all-capitals block straight after a block that is only a label (`ARTICLE 5`, `SCHEDULE A`, `1.`) is that label's title. It opens no heading, so the label's node stays open and keeps the clauses that follow. A title in title case is already part of the node | new |
| **Contents line.** A block is a contents entry, and ignored, when it holds a dot leader anywhere (four or more full stops, with or without a space between them, or an ellipsis character), or when it is one line and the text after its label ends in a space or a tab and one to three digits. A year has four digits, so a clause that ends in one is a clause. A capitals line goes through the same test before it becomes a heading | new |
| **Bare number.** A typed decimal whose first line is the number alone, with no full stop and no title, is ignored. It is a page number. `3.` with its full stop is a label | new |

### 7.7 Definitions

A defined term is a `definition` node that spans the quoted term with both quotes, sits one level below the innermost open node (or below the table), and has the term as its label. **new**

| Rule | Since |
|---|---|
| Quotes are straight or curly. The term has 1 to 80 characters and may wrap a line | new |
| Forms: `"T" means`, `shall mean`, `has the meaning`, `have the meaning`, `shall have the meaning`, `refers to`, and `(the "T")` or `("T")` | new |
| The label drops trailing `,`, `.` and `;` and collapses white space | new |
| An empty or space-padded term is not a definition, and neither is a quoted phrase with none of these forms around it | new |

### 7.8 Tables

Each outermost DOCX table is one `table` node, one level below its container. A nested table has no node. Labels and headings are not read inside a cell, so a table is a leaf for labels. A definition in a cell is a child of the table node. PDFs have no table nodes. **new**

### 7.9 PDF block cuts at list item markers

The tree reads a label at the start of a block (7.3), so where a PDF block starts decides where a label can sit. A PDF line starts a block when it opens with a list item marker, then a space or a tab, then text. A marker alone on its line starts nothing, and neither does a bare number (`30 days`). `pdf.py` holds the whole marker set in one place. **new**

| Group | Markers | Since |
|---|---|---|
| Numbering | `1.`, `1.1`, `1.1.1.`, `(a)`, `(iv)`, `(3)` | 1.0.0 |
| Item | `a)`, `1)`, `iv)`, `A.`, `II.`, `i.`, `ii.`, and the bullet glyphs U+2022, U+25E6, U+25AA, U+25CF, U+25CB, U+25A0, U+25BA, U+00B7 and U+F0B7 | 1.2.0 |

A line that only looks like a marker starts no block, in both groups: **new**

- The word after the marker is `of`, as in a section reference that wrapped onto a new line (`4.2 of ...`, `(b) of ...`).
- The marker is a single capital letter with a full stop, and the next word is another initial (`A. K. Sharma`, `R. S.`) or a number (`S. 138`).
- The marker is a number and the next word is `lakh`, `lakhs`, `crore`, `crores`, `per`, `percent`, `%` or `times`, as in the start of an amount that wrapped (`1.5 per cent`).

The two grammars differ on purpose. A marker cuts a block, and only 7.3 makes a node, so `a)`, `1)`, `i.`, `A.` and a bullet start a block and give no node (12.6). Cutting adds no node and moves none: on all 25 contracts the node counts are the same at 1.1.0 and 1.2.0. **new**

A cut at a numbering token also renews what the left-edge rule compares against: a return to the left edge ends a block only when the block began at the edge. A cut at an item marker leaves that comparison alone, so a paragraph that returns to the edge after indented items still starts its own block, as it did at 1.1.0. A first-line indent in a numbered paragraph keeps its wrapped lines in the block, also as at 1.1.0. **new**

The cut changes block boundaries only. Both separators are `\n`, so `source_text`, `text_sha256` and every offset are identical at 1.1.0 and 1.2.0. 1.2.0 drops a 1.1.0 cut only where one of the three guards above applies. **new**

## 8. Party nodes and `name_span`

Built in part 2-0C and shipped as `parser_version` 1.3.0 (2.1). The code is `app/parsing/parties.py`. Part 2-0D shipped first as 1.2.0 and changed no field (7.9), so the detector reads the cut blocks.

The frontend lists the parties of a contract and must never cut a name at a comma, so the parser decides where a name ends (`FrontendDesign.md` 17.7, BR). The shape:

- `StructureNode.kind` has the value `party`.
- Every node of kind `party` carries `name_span`: `{"start": int, "end": int}` in code points into `source_text`, in the same coordinates as the node's own `start` and `end`.
- `name_span` lies inside the node's range and covers the party's name alone (`ABC Technologies, Inc.`), not the defining phrase around it (`(the "Supplier")`).
- `name_span` is `null` when the parser cannot isolate the name, and a null span reads as the whole node text. Nodes of other kinds have no `name_span` key.

The schema requires the key on a party and forbids it on any other node. The text-free form (section 2) keeps `name_span`, because it holds offsets only, and a party's `label` is `null` in every form, because a name is file text.

### 8.1 Where the parser looks

Only the preamble: the text before the first numbered node (a section, clause, subclause, schedule, or a heading that has a label), or the first 5,000 code points when there is none. Of either, the parser reads no more than the first 20,000 code points (1.4.0), so a party after that point is not found, and one that starts before it ends there. A run of up to three level 1 numbers at the head of the document that a restart at 1 replaces (7.4) is not a numbered node here, so the preamble ends at the restart. A party node lies inside the preamble. Nothing outside it changes. **new**

### 8.2 What makes a party

A party is a segment of the preamble that ends at an anchor or at a list boundary. Matching ignores case. **new**

| Trigger | Rule |
|---|---|
| Lead-in | A line that is `BETWEEN` or starts with it, or `by and between` (it may wrap a line). The first party starts after it |
| Anchor | `hereinafter referred to as` or `hereinafter called`. It closes the segment before it. The defining phrase is the bracket that holds the anchor, else the quoted short name that follows it, else the anchor words. A short name with no quotes stays outside the node |
| List boundary | A standalone `AND` line. In a `by and between` sentence with no anchor, the first `and` outside brackets and quotes. After a `BETWEEN` line, each item that starts with a number (`1.`, `(2)`) is a party. The last party with no anchor ends at the end of its block |

The segment begins after the lead-in word, the `AND` line, the connective or a list marker (`1.`, `(a)`, `B.`; an initial such as `R. K.` is no marker). With none of these before an anchor, it begins at the start of the block, and after an earlier party it begins after the last connective `and` that follows that party. It must begin with a letter, a digit, a quote or `[`, so a lone `Between.` makes nothing. An `AND` line starts a party only within 400 code points of the party before it.

**Lone anchors.** An anchor with no `between` word and no standalone `AND` line since the party before it closes a party only when its short name starts with a party role word: Party, Contractor, Supplier, Vendor, Purchaser, Buyer, Seller, Client, Employer, Owner, Lessor, Lessee, Licensor, Licensee, Consultant, Company, Bank, Institute, University, Authority, Government, Disclosing Party, Receiving Party, First Party, Second Party. Without one, the anchor defines a price, a project or a document, or repeats a party already found, and makes nothing. The short name is the quoted string in the defining phrase, else the 60 code points after the anchor. An anchor whose segment overlaps a party already found is skipped. A preamble with no trigger gives no party node and no warning, because a missing party is no error. **new**

### 8.3 The node

`kind` is `party`, `parent_id` is `null`, `level` is 1, and `label` is `null`. The range is the whole segment, from its first character up to and including the defining phrase. A party holds no clause nodes. A definition node (7.7) inside the range stays where it was. **new**

### 8.4 A numbered party list

When 1.2.0 read the items of a numbered party list in the preamble as clause nodes (`1.` and `2.`, 12.6), 1.3.0 replaces the items that overlap a party node with party nodes. A child of a replaced item goes up to the item's parent, and the ids are numbered again in the order of `start`, then `level`. A recital list that overlaps no party keeps its nodes. **new**

### 8.5 `name_span`

It runs from the segment's first character that is not a space to just before the first comma, `(`, ` a company`, ` having`, ` represented`, ` through`, ` incorporated`, ` registered`, ` residing`, ` acting` or ` hereinafter`, with spaces and quotes trimmed from both ends. The last stop keeps the defining phrase out of a name that has no comma or bracket in front of it. It is `null` when the result is empty, longer than 150 code points, or starts with a lowercase letter. **new**

### 8.6 Not built

The defined short name (`the "Supplier"`) is not stored, because no field holds it. Part 3-A needs it for polarity and records the question (`Phases.md`). The parties table (2-0A counted none) is not read, because tables are leaves for labels (7.8).

### 8.7 Observed before the design, and measured after it

Observed on contracts 001 to 025 (part 2-0A, 31 October 2026, and part 2-0D for the replacements 002 and 003, 1 November 2026). This is data for that design, and no rule. All 25 files parse, and 23 of them introduce parties. A file can use more than one form.

| Form | Files |
|---|---|
| `BETWEEN` and `AND` list | 11 |
| `by and between` sentence | 10 |
| `hereinafter referred to as` anchor (`called` in 8 files, `referred to as` in 13, both in 3) | 19 |
| Parties table (two tables of field labels, one per party, with no values in the text layer) | 1 |
| Another form (a sentence that places each party on one side of the deal in formal wording, in four files, three of them templates with blanks; a letter with sender and recipient address blocks; a one-signatory form with fill-in fields; a sentence that names both parties and defines no short name) | 7 |
| No recognisable party (platform terms that name roles only, a cover note) | 2 |

The party block sits before the first numbered clause in all 23 files, and the first anchor starts within 650 characters in 18 of the 19 files that have one. Short names come in quotes inside brackets, in quotes alone, in brackets alone, bare, and in mixed styles. A party can be a blank to fill in (three templates), and one template defines a short name with `hereinafter` and no verb. `Phases.md` 2-0C holds the file numbers per form and the cases a detector must survive.

Measured on the same 25 files at 1.3.0 (part 2-0C, 3 November 2026). **The rules were tuned on these 25 contracts and measured on them, so every figure here is optimistic.** A reading of each party node, by file number and offsets only:

| Measure | Result |
|---|---|
| Party nodes | 45: 42 are a party and 3 are not, precision 93.3 percent. Without the lone-anchor rule the same code gave 61, 46 and 15 (75.4 percent) |
| Files | 20 of the 23 files with parties get at least one party node. The 3 that get none are 003 (a parties table), 013 (a letter) and 018 (a one-signatory form). Neither of the 2 files without parties (008, 009) gets one |
| By form of 2-0A | Every one of the 11 `BETWEEN` files, the 10 `by and between` files and the 19 anchor files gets at least one party node |
| Missed parties | 7 that a trigger could reach (004, 006, 010, 017, 022 and two in 025: a lone anchor without a role word, or a party merged into the node before it) and 3 in a form no trigger reads (013 twice, 018). The two parties of 003 sit in tables and are out of scope |
| Names on the 42 | 14 exact, 6 wrong, 5 null (4 of them hide a name in the text, which starts in lower case or in an OCR error) and 17 blanks, where the span covers fill-in text such as a row of underscores |
| Text | `source_text`, `text_sha256` and the block count equal 1.2.0 on all 25. The non-party node count equals 1.2.0 on 24 and is 1 lower on 025 (8.4) |
| The 20,000 code point cap (1.4.0, part 2-R) | On all 25 files the output equals 1.3.0 except for the version stamp: the text, the blocks, every offset and every node, the 45 party nodes among them. The latest party starts at offset 1,534 and the first numbered node starts no later than 6,446 |

## 9. Errors

A rejected file raises `ParseError`. Its message is the code alone, so no document text leaks through it. The codes are the ones in `errors.py`, unchanged since the first message except that `PARTIALLY_SCANNED_PDF` moved to the warning list.

| Code | Raised when | Since |
|---|---|---|
| `EMPTY_FILE` | The input has no bytes | same |
| `FILE_TOO_LARGE` | The input is over 10 MiB | same |
| `UNSUPPORTED_TYPE` | The file does not start with the ZIP signature and has no `%PDF-` in its first 1,024 bytes, or it is a ZIP that does not hold `word/document.xml`. A PDF with bytes in front of the header (a newline, a byte order mark, junk) parses when the header ends inside the first 1,024 bytes: the parser cuts the bytes off before it reads the file. A ZIP signature is checked first, so a package is never read as a PDF. A macro-enabled document (`word/vbaProject.bin`) and an encrypted DOCX end here too | refined |
| `MALFORMED_FILE` | A library could not read the file: a damaged PDF, an unreadable archive, a package python-docx cannot open (strict OOXML, a template), XML nested deeper than 256 levels, a lone surrogate in the text, a DOCX part that has a DOCTYPE, a footnote or endnote whose `w:id` is missing, signed or longer than nine digits, a PDF whose cross-reference sections and objects take more than twice its size to parse | refined |
| `ENCRYPTED_PDF` | A PDF needs a password to open. An owner-password file that opens without one parses | refined |
| `SCANNED_PDF` | Every page that has content is scanned. A blank page does not count | refined |
| `TOO_MANY_PAGES` | A PDF has more than 100 pages. Checked before any text is read | same |
| `TOO_MUCH_TEXT` | The decoded page content passes 8 MiB (PDF), or a PDF content stream names more than one filter that can grow the data (Flate, LZW or RunLength), whatever it holds, or everything a PDF decodes passes 24 MiB (section 11), or the work of reading a PDF passes a limit in section 11 (operators, operators run again, `Do` operators, glyphs or priced work), or the XML of a DOCX passes 16 MiB in all, or a DOCX package holds more than 1,000 members, or a DOCX holds more than 100,000 paragraphs, empty ones included, or the text passes 500,000 code points (PDF and DOCX) | refined |
| `ARCHIVE_TOO_LARGE` | The members of a DOCX archive inflate to more than 100 MiB. The parser counts the bytes it reads, and stops at the limit | refined |
| `ARCHIVE_UNSAFE` | A member name is absolute, has a drive letter or has a `..` segment, after backslashes become slashes. Or a member uses a compression method other than stored or Flate | refined |
| `TRACKED_CHANGES_PRESENT` | `ins`, `del`, `moveFrom` or `moveTo` appears in the document, a header, a footer, the footnotes or the endnotes, in any element position. The user accepts all changes and uploads again | refined |
| `NO_TEXT_FOUND` | The file parses and holds no text, such as an all-blank PDF | same |

## 10. Warnings

A warning is `ParseWarning(code, page, detail)`. `page` is a 1-based PDF page or None. `detail` is a short fixed string, never document text. The file is parsed. Reader warnings come first, in the order the reader met them (PDF pages in order), then the structure builder's.

| Code | When | `page` | `detail` | Sets `partial` | Since |
|---|---|---|---|---|---|
| `COLUMN_ORDER_UNCERTAIN` | A PDF line that crosses a gutter sits between two runs of column rows, so the order around it is a guess. A full-width title above the columns or a full-width line below them does not trigger it | the page, once per page | None | no | refined |
| `MORE_THAN_TWO_COLUMNS` | A PDF page has two or more gutters and keeps row order | the page | None | no | same |
| `BLANK_PAGE` | A PDF page holds neither text nor an image | the page | None | no | same |
| `PARTIALLY_SCANNED_PDF` | A PDF page is scanned and the file has other pages with content. It was an error code in the original spec | the page, once per scanned page | None | yes | refined |
| `UNMAPPED_GLYPHS` | More than 25 percent of a PDF page's glyphs have no text mapping, because the font carries no Unicode map. Each such glyph stays in `source_text` as `(cid:` and its number and `)`, for example `(cid:65)`, and counts as one glyph, not eight characters. The share is counted over all the page's words, margins included. A file whose every page is like this still parses | the page, once per page | None | yes | new |
| `NUMBERING_AMBIGUOUS` | A numeral that continues both as a letter and as a numeral (7.4) | the block's page, once per page | None | no | refined |
| `NUMBERING_NOT_RENDERED` | A DOCX list number could not be worked out: a missing or unreadable numbering definition, a number format other than decimal, letters and roman numerals, a value over a bound, or a cell block that joins several numbered paragraphs | None | None | no | refined |
| `TEXT_BOX_CONTENT` | A DOCX holds a text box outside `mc:Fallback`. Informational: the text is read | None | None | no | refined |
| `EMBEDDED_OBJECT` | A DOCX paragraph holds `w:object`. The object's content is not read | None | None | yes | refined |
| `UNSUPPORTED_DOCX_FEATURE` | A DOCX block-level child the reader does not know was skipped | None | `altChunk` or `unknown_block` | yes | refined |

`TEXT_BOX_CONTENT`, `EMBEDDED_OBJECT`, `NUMBERING_NOT_RENDERED` and each `UNSUPPORTED_DOCX_FEATURE` detail appear once per document.

## 11. Limits

| Limit | Value | Error | Since |
|---|---|---|---|
| Input size | 10 MiB | `FILE_TOO_LARGE` | same |
| PDF pages | 100 | `TOO_MANY_PAGES` | same |
| Decoded PDF page content, content streams and Form XObjects, each stream counted once | 8 MiB, decoded incrementally and aborted as soon as the total passes. A stream with more than one growing filter (for example Flate twice) counts as over the limit without being decoded | `TOO_MUCH_TEXT` | refined |
| What a PDF decodes, object streams, fonts and ToUnicode maps included. Flate, LZW and RunLength count each byte that comes out. A filter stage written in pure Python also counts bytes for each byte it reads, before it runs: 16 for LZW, 12 for the PNG predictor, 6 for ASCII85, 4 for RunLength and the TIFF predictor. A ToUnicode range that counts up from one destination counts what it copies past 8 bytes for each code. A stream with no filter, and an ASCIIHex stage, count nothing | 24 MiB, counted as each stream decodes and stopped as soon as the total passes | `TOO_MUCH_TEXT` | new |
| Operators the content of every page runs, the forms it draws included. A form drawn twice counts twice | 1,230,400, the densest real page times 100 pages | `TOO_MUCH_TEXT` | new |
| Operators one page runs, forms drawn included | 49,216, four times the densest real page | `TOO_MUCH_TEXT` | new |
| Operators run again from a content stream that already ran: a form drawn again, content that pages share, or a stream listed twice in one page's contents. A last operator with no byte after it counts with the stream that follows, so the count is off by one at such a boundary | 25,000 | `TOO_MUCH_TEXT` | new |
| `Do` operators, each of which draws a form or an image | 2,000 | `TOO_MUCH_TEXT` | new |
| Selected Python work of pdfminer, priced in nanoseconds before it runs: each byte of a Unicode map, a Type 1 font program or an object stream each time it is parsed, each entry a map or width range adds, each font built, each resource entry set up, each content stream opened at every draw, each byte of a content stream that runs again, each cross-reference lookup and listed entry, each read of a TrueType program, each item of a list walked to build a font or a page, and each key of a page tree node, a font or a resource dictionary | 2,500,000,000 ns, in units of the slowest input found for each kind of work | `TOO_MUCH_TEXT` | new |
| Glyphs one page draws, counted as they are drawn, forms included. A form drawn twice counts twice | 100,000, 14.8 times the densest real page (6,739) | `TOO_MUCH_TEXT` | new |
| Glyphs the file draws, spaces and glyphs with no text included | 1,000,000, 5.8 times the most a real file draws (172,994) | `TOO_MUCH_TEXT` | new |
| Text | 500,000 code points. A PDF stops as soon as the glyphs drawn hold more than that many code points that are not whitespace, or the words of the pages read so far do | `TOO_MUCH_TEXT` | refined |
| Bytes of a PDF parsed as cross-reference sections and objects | Twice the file's size | `MALFORMED_FILE` | new |
| References followed to reach one PDF object | 32. A longer chain reads as a missing object | None | new |
| DOCX members, the entries of the package | 1,000, 27 times the most a real file holds (37) | `TOO_MUCH_TEXT` | new |
| DOCX XML, every member of the package whose first bytes read as XML, together | 16 MiB, counted as the members are read, 18.7 times the most a real file holds (898,646 bytes) | `TOO_MUCH_TEXT` | new |
| DOCX paragraphs, every part together, empty ones included | 100,000 | `TOO_MUCH_TEXT` | new |
| DOCX archive, total uncompressed size, counted as the members are read | 100 MiB | `ARCHIVE_TOO_LARGE` | refined |

The decode budget bounds size. The work limits bound much of the time pdfminer spends on what it decodes: operators, draws, glyphs and priced work. Each is sized from the real files in `data/` and from the slowest input found for each kind of work (`BuildLog.md`, 5-B2 and 5-B3). The API runs each parse in its own child process with a wall-clock kill of 120 s and a memory cap of 1,536 MiB (Phase 2, part 2-C, `API.md` section 9), which stays the last bound. Section 12.4 has the measurements and what the limits do not see.

## 12. Ceilings: what the parser cannot see or fix

The first message listed no ceilings, so this whole section is new. The last column says whether anything in the output marks the case.

### 12.1 Content the parser does not read

| Case | Marked |
|---|---|
| Text drawn as vector outlines, and scanned content in a file that also has real text. There is no OCR | A scanned page: `PARTIALLY_SCANNED_PDF` and `partial`. Outlined text: no |
| PDF form fields and annotations. A Widget or FreeText annotation with text sets `partial`. Other annotation types, and a value held only on a parent field, are not checked | `partial` for the first kind only |
| DOCX inline math, chart text, SmartArt text and comments | No |
| DOCX block-level math (`m:oMathPara`) and other unknown block children | `UNSUPPORTED_DOCX_FEATURE` and `partial` |
| A DOCX part that no relationship reaches | No |
| DOCX symbol characters (`w:sym`) and footnote reference marks add nothing, so a note's text carries no marker back to its place in the body | No |
| A text box is read at its anchor paragraph, not by where it sits on the page | No |
| Rotated PDF pages are not supported. Reading order and block boundaries there are not reliable | No |
| An image that holds words and covers under half a page (a process diagram, a screenshot of a web page). The page is not image-dominant, so it is not scanned, `partial` stays false, and the words are not in `source_text`. Seen in 2-0A on two pages of one how-to sheet | No |

### 12.2 Text effects

| Case | Marked |
|---|---|
| A DOCX page or column break adds nothing, so the words on either side fuse (`before` and `after` become `beforeafter`) | No |
| `w:noBreakHyphen` becomes ASCII `-` | No (listed in 3.3) |
| PDF space runs collapse and U+00A0 becomes U+0020 | No (listed in 3.3) |
| Up to 25 percent of a PDF page's glyphs can have no text mapping. Each shows in `source_text` as `(cid:N)`, with no warning | No |
| A PDF font whose Unicode map is wrong gives plausible letters that are the wrong ones. There is no `(cid:N)`, so nothing sees it | No |
| A PDF whose text layer prints each character two or three times (a double-strike effect) puts the doubled letters in `source_text`, so words no longer match a keyword or a dictionary. Offsets stay exact. Seen in 2-0D in one of the 25 files (003): 543 of its 725 long words | No |
| DOCX hidden text (`w:vanish`) is read like any other text, so `source_text` holds what the author hid. An `mc:AlternateContent` with more than one `mc:Choice` gives the text of every branch, because `Requires` is not evaluated. Only `mc:Fallback` is skipped | No |

### 12.3 PDF reading order and blocks

| Case | Marked |
|---|---|
| **Fused unspaced paragraphs.** Paragraphs with no spacing, no numbering and no indent fuse into one block per page. Nothing in the geometry separates them. Offsets stay exact, so only the block and the node that starts in it are coarser. Measured on contracts 001 to 025 (parts 2-0A and 2-0D, the final set): no page has its whole body in one block. At 1.1.0, 10 of the 21 PDFs had a block that holds two or more paragraphs, on 15 pages in all, many of them runs of list items that start with `a)`, `1)`, `i.`, `A.` or a bullet glyph. Part 2-0D cuts at those (7.9) and closed four files (002, 012, 023, 025). At 1.2.0, 6 files and 9 pages still fuse, which is above the fix threshold of 3 and stays a recorded ceiling (a lower bound: a file 2-0D did not change keeps its 2-0A reading). Why: 007 has scan-mangled labels and an unnumbered line under an item. 008 has a label column. 010 has unnumbered paragraphs beside a table that is read row by row. 011 has lowercase `a.` to `e.` items, a shape 7.9 does not cut. 016 has two unnumbered paragraphs in one block. 020 has the parties and the recitals in one block | No |
| First-line indents with no paragraph spacing and no numbering put block boundaries one line late | No |
| Three look-alikes of a list marker still cut a block, because 7.9 does not guard them: an initial before a surname (`A. Sharma`), a case citation that wraps to a line start (`v. State`, where `v.` reads as a numeral), and an indented list item whose wrapped lines return to the left edge, where each wrapped line starts its own block (also at 1.1.0). Offsets stay exact. Part 2-0D probed these on synthetic lines and did not count them on the 25 contracts | No |
| A page that fills its margins breaks one paragraph into several blocks | No |
| A two-column table is read as two columns, because its geometry matches a two-column page. Tables with three or more columns read row by row. A list with a hanging label column reads the same way: the labels form one block and the item text another (seen on 4 pages of 2 files in 2-0A) | The second only: `MORE_THAN_TWO_COLUMNS` |
| Three or more columns of running text read across | `MORE_THAN_TWO_COLUMNS` |
| A bare number that is the first or last row of a page is decoration, even when it is a table cell or a list marker on its own line | No |
| A page number on a line with other text (`Agreement 12`) is decoration only when the line repeats on enough pages. Seen in 2-0A in a 33-page file whose footer is the page number, a vertical bar and the word Page: the footer is decoration on pages 10 to 33 and body text on pages 1 to 9, where it opens nine false level 1 nodes | No |
| Overlapping images count twice toward the image share | No |
| A file with a broken page tree and no pages reports `NO_TEXT_FOUND` | Yes, by the error |

### 12.4 Safety limits

| Case | Marked |
|---|---|
| The 24 MiB decode budget bounds the bytes a PDF decodes, not what pdfminer then does with them. The work limits in section 11 price that work for the cases measured in 5-B2: a Unicode map or an object stream of 23 MiB, a range of 4 billion codes, a form of direct fonts drawn 2,000 times. Each ends in `TOO_MUCH_TEXT` in 0.2 to 3.2 s on Linux. A Type 1 font program of 4 MB, timed in one process on Windows, ends there too. The 5-B review then built files that made pdfminer, pdfplumber or the parser walk the same data again and again, and closed each one (`BuildLog.md`, 5-B review). Every round of that review found more, so there are others. The parser leaves a CCITT fax stream as stored, as pdfminer leaves the other image codecs, so a page whose content claims that filter is read from its stored bytes. The API's child process memory cap is the last bound (2-C). Of three 8 MiB PDFs built in 2-C, before 5-B2, the mix of operators and text peaked at 1,028 MiB of committed memory and the one of paths at 1,332 MiB | No |
| The decode budget bounds size and not time. Since 5-B2 the work limits bound the time of operators, draws and priced work: 17 probe files that took 5.8 to 120 s before end in under 3.3 s. Since 5-B3 the parser also counts glyphs as the interpreter draws them, drops each page's layout once its words are read, and prices the bytes of a content stream that runs again. A 5,000 glyph string in a form drawn 100 times, which parsed as 500,000 characters, now ends in `TOO_MUCH_TEXT` in 0.61 s on Linux. Five kinds of work still run longer than a few seconds. No price covers the first run of a content stream: one 8 MiB stream of names with no space between them takes 16 s. Ten pages of 99,999 spaces, just inside the glyph limits, take 17 s. A file near the operator backstop, 26 pages of 48,000 operators each, took 7.24 s (6.3, 6.8 and 12.9 s in earlier runs). An inline image of 8 MiB of false ends took 4.50 s, linear since 5-B2, where pdfminer's own ran to the kill. A cross-reference entry that points at junk sends pdfminer to the end of the file, up to three times before the limit on parsed bytes: on Linux, 100 keys over 9 MB of numbers took 16 s. The API's child process kill is the last bound, at 120 s. In 2-C, before 5-B2, the slowest case, an 8 MiB stream of operators and text, took 22.55 to 22.72 s in three runs | No |
| A DOCX part is parsed in full before any of its text can be counted, so the parser caps all the XML of a package at 16 MiB (5-B3). At the cap, one part of 2.8 million empty runs takes 2.5 s at 434 MiB of address space on Linux, and one of 1.9 million elements with an attribute each takes 1.9 s at 747 MiB, 49 percent of the child's 1,536 MiB cap. The count goes by a member's first bytes and not by its name or content type, which a hostile file chooses. So a member that starts like XML counts even when nothing would parse it, an SVG picture for one, and the parser refuses a package with more than 16 MiB of such members. The count misses XML in an encoding that hides the first `<`, such as EBCDIC, and the pinned reader refuses such XML | No |
| An owner-password PDF parses. The parser does not enforce usage permissions | No |
| An encrypted DOCX reports `UNSUPPORTED_TYPE`, not `ENCRYPTED_PDF`, because it is not a ZIP | Yes, by the error |
| A chain of 3,000 nested Form XObjects makes pdfminer fail, and the file is `MALFORMED_FILE` | Yes, by the error |

### 12.5 DOCX numbering

| Case | Marked |
|---|---|
| Word's finer restart rules inside one list are not modelled: a level override with no start override, and a restart in the middle of a list. A label can be wrong | No |
| A level named only through a style whose numbering has no level reads as level 0 | No |
| A numbered list in a header continues the body's count, because the counters are shared | No |
| Formats other than decimal, letters and roman (ordinal, cardinal text, leading zero, non-Latin scripts) give no label | `NUMBERING_NOT_RENDERED` |

### 12.6 Structure tree

These are the cases where the tree is wrong or coarse and offsets are still exact. No warning marks any of them.

| Case | Effect |
|---|---|
| **Athens-style lists.** A numbered list inside a section that shares numbers with the section sequence takes them. In one agency agreement a definitions list `1.` to `6.` inside Section 4 took 5 and 6, so Sections 5 and 6 are missed and two false nodes `5` and `6` appear. A Part A and a Part B pair that restarts after a long run reads as a list inside the clause. Separate sequences for heading words and bare numbers would split these, and would then open the list items as level 1 nodes, which cuts Section 4 short. Not built. Measured on contracts 001 to 025 (parts 2-0A and 2-0D): 0 of the 25 files, so no fix part is planned | Missed and false sections |
| A short all-capitals line is a heading and closes open nodes. Seen: signature block names, formula words (`MULTIPLIED BY`), and a page header that was not marked as furniture | Nodes end early |
| A numbered list at the top of a document (`1.` and `2.`) opens two level 1 nodes. The clause sequence then replaces its run by restart, and the two nodes stay. Since 1.3.0 the items of a party list that overlap a party node become party nodes (8.4), and the other lists stay false nodes. The same happens with a recital list of three items before the clauses (two files in 2-0A, three false nodes each), with the first item of a numbered list under an unnumbered heading (one scanned file, four false nodes with its party list), and with a witness list in a signature block (`1.` and `2.`, twice in one file in 2-0D: four false level 1 nodes) | Two or more false nodes |
| A preamble longer than 20,000 code points. The party search stops there (8.1). Measured on contracts 001 to 025 (part 2-R): 0 of the 25 files, since the first numbered node starts no later than 6,446 | A party after the cut is missing, and one that starts before it ends at it |
| A Word list whose first item is an empty numbered paragraph is not read when it is a nested decimal (`1.1` empty, `1.2` first), a letter list or a numeral list. A top-level decimal list is read. A gap in the middle of any list is read (7.5) | A list is missed |
| In a PDF, and in a DOCX whose list is typed, a numeral list that opens right after `(h)` reads `(i)` as the ninth letter, because there is no Word level to tell the two apart. Its other numerals stay inside that node. A Word list is read right (7.4), unless letters and numerals share one level in different lists, which the parser cannot tell apart because the number format is not passed on. Seen in a state government services template (`(h) a reference to:` then `(i)` to `(iv)`), which now gives `(h)` four numeral children. Measured on contracts 001 to 025 (parts 2-0A and 2-0D): 0 of 25 files for the PDF and typed-list case, and 0 of 4 Word files for the shared level. File 005 puts letters and numerals on one Word level, and the tree is right, because its numeral label `i)` is not read (next row). No fix part is planned | One coarse node, wrong level |
| Numbers inside a table cell are not read, so a contract laid out as one large table has a `table` node and no clauses | No clauses |
| A contents page with neither a dot leader nor a trailing page number is read as clauses | False nodes |
| A definition in a form that is not listed (`X shall be construed as`) is not found, and a quoted term at the end of one block with its verb at the start of the next is missed | Missed definition |
| A typed list that opens above 1 is body text | A list is missed |
| A typed label that follows white space at the start of a Word paragraph (a tab or spaces before `(a)`) is body text, because a label is read only at the first character of the block. The white space stays in `source_text`. Seen in 2-0A in one Word file (001), where six items of a lettered list give no nodes | A list is missed |
| A list label with only a closing bracket (`a)`, `i)`, `1)`) or only a full stop (`a.`, `i.`, `A.`) is body text, because 7.3 needs both brackets for a letter or a numeral. A Word list that numbers this way gives a label, and the tree still skips it. Since 1.2.0 a PDF line that opens this way starts a block (7.9), so the block is cut and the tree still skips it. Seen in 2-0A in two Word files (`i)` to `v)` and `a)` to `d)`) and in the PDF lists behind the fused blocks in 12.3, and in 2-0D in a bank's format of agreement (002), whose clauses `1)` to `10)` give no nodes | A list is missed |
| A row of column letters at the head of a PDF table (`(a) (c) (e)`) reads as the label `(a)` and opens a false node, because a PDF has no table nodes (7.8). Seen in 2-0D in one file (003), one false node | One false node |
| **Party nodes (section 8).** A lone anchor (8.2) whose short name is not a role word makes no party, so a party defined as `the "Bidder"` or `the "Disclosing Entity"` with no `between` word or `AND` line before it is missed. Seen in 4 files in 2-0C (004, 006, 017, 025). A party defined with `hereinafter` and no verb, or with a broken word (`herein/after`), has no anchor. Seen in 010 and 022, where the party before it ends up in the same node | A party is missed or merged |
| A party in a form that no trigger reads: a letter with sender and recipient blocks, a one-signatory form with fill-in fields, a parties table. Seen in 013, 018 and 003 | No party node |
| A party node can hold more than one party or too much text: a `BETWEEN` line over a long block (024, 025), or a cover page that repeats the parties before the body (015, 020 to 023), which gives one node per mention. A name can start with an OCR error in lower case (`lndian`) or run on into the next line, and a blank party (a row of underscores or dots) gives a span over the fill-in text | A wrong or null `name_span`, a repeated party |
| The detector was tuned on contracts 001 to 025 and measured on them (8.7). Its precision on other files is not known | An optimistic figure |

## 13. A worked example

The fixture is a six paragraph DOCX. Its `source_text` has 208 code points:

```text
SERVICES AGREEMENT
1. Definitions
1.1 In this Agreement the following words have these meanings.
(a) "Services" means the work described in Schedule 1.
2. Term
2.1 This Agreement starts on the Effective Date.
```

Blocks (`text` is `source_text[start:end]`):

| id | start | end | locator | text |
|---|---|---|---|---|
| `b0001` | 0 | 18 | `{"part": "document", "paragraph": 1}` | `SERVICES AGREEMENT` |
| `b0002` | 19 | 33 | `{"part": "document", "paragraph": 2}` | `1. Definitions` |
| `b0003` | 34 | 96 | `{"part": "document", "paragraph": 3}` | `1.1 In this Agreement ...` |
| `b0004` | 97 | 151 | `{"part": "document", "paragraph": 4}` | `(a) "Services" means ...` |
| `b0005` | 152 | 159 | `{"part": "document", "paragraph": 5}` | `2. Term` |
| `b0006` | 160 | 208 | `{"part": "document", "paragraph": 6}` | `2.1 This Agreement starts ...` |

Offsets 18 to 19 and 33 to 34 are the `\n` between blocks. Nodes:

| id | parent | kind | label | level | start | end | text |
|---|---|---|---|---|---|---|---|
| `n0001` | None | `heading` | None | 1 | 0 | 18 | `SERVICES AGREEMENT` |
| `n0002` | None | `section` | `1` | 1 | 19 | 151 | `1. Definitions` to the end of `(a)` |
| `n0003` | `n0002` | `clause` | `1.1` | 2 | 34 | 151 | `1.1 In this Agreement ...` to the end of `(a)` |
| `n0004` | `n0003` | `subclause` | `(a)` | 3 | 97 | 151 | `(a) "Services" means ...` |
| `n0005` | `n0004` | `definition` | `Services` | 4 | 101 | 111 | `"Services"` |
| `n0006` | None | `section` | `2` | 1 | 152 | 208 | `2. Term` and `2.1 ...` |
| `n0007` | `n0006` | `clause` | `2.1` | 2 | 160 | 208 | `2.1 This Agreement starts ...` |

`source_text[101:111]` is `"Services"` with both quotes, and the node's label is `Services`. There are no warnings, no decorations, and `coverage` is `pages_total: None, pages_with_text: None, chars: 208, partial: False`.

A PDF block, from a six page fixture with the header `ACME SERVICES AGREEMENT` and the footer `Page n of 6` on each page. The first page gives:

| id | kind | start | end | page | bbox | locator | text |
|---|---|---|---|---|---|---|---|
| `b0001` | `header` | 0 | 23 | 1 | `(72.0, 32.9, 205.5, 41.9)` | `{"page": 1, "block": 1}` | `ACME SERVICES AGREEMENT` |
| `b0002` | `text` | 24 | 95 | 1 | `(72.0, 91.3, 278.6, 130.3)` | `{"page": 1, "block": 2}` | `1. Clause 1 of the Agreement` and a second line |
| `b0003` | `footer` | 96 | 107 | 1 | `(250.0, 752.9, 296.0, 761.9)` | `{"page": 1, "block": 3}` | `Page 1 of 6` |

The first two entries of `decorations` are `[0, 23]` and `[96, 107]`. Page 2 starts after `\n\n` at offset 109.

## 14. Changes since the first message, at a glance

**New** (not stated before):

- Word list labels and levels in the locator (`list_label`, `list_level`), and the cell, segment and merge rules (4.3).
- The page separator rule for pages with no block, the PDF block order and the unit of `bbox` (3.2, 4.2, 4.3).
- Decoration: the 8 percent margin zone, the repetition rule, a block of its own for each candidate, and DOCX header and footer parts (section 5).
- DOCX text rules for tabs, breaks, field results and empty paragraphs, the `noBreakHyphen` effect, and the lone surrogate error (3.1, 3.4).
- `coverage.pages_with_text` leaving out scanned pages (section 6).
- Structure: node kinds and label format, the run of 3, the prefix rule, schedules clearing sequences, typed numbers never skipping ahead, Word lists opening above 1, the gap rule of 1-F, capitals headings, titles, contents lines, bare numbers, definitions, tables, and header, footer and footnote blocks never read (section 7).
- The DOCX paragraph limit (section 11).
- The `UNMAPPED_GLYPHS` warning (sections 6 and 10).
- `parser_version` 1.1.0 and the versioning rule (2.1). Version 1.2.0 adds the PDF block cuts at list item markers (7.9). Version 1.3.0 adds the party nodes and `name_span` (section 8). Version 1.4.0 caps the party search at 20,000 code points (8.1). Version 2.0.0 adds the limits of phase 5-B (sections 2.1 and 11).
- The ceilings (section 12), the command line and the schema (section 2). The text-free form also leaves out `list_label` and sets a definition's label to `null`.

**Refined** (stated before, now exact or changed):

- `warnings` order, and the meaning of `COLUMN_ORDER_UNCERTAIN`, `PARTIALLY_SCANNED_PDF` (an error code in the original spec), `NUMBERING_AMBIGUOUS`, `NUMBERING_NOT_RENDERED`, `TEXT_BOX_CONTENT`, `EMBEDDED_OBJECT` and `UNSUPPORTED_DOCX_FEATURE` (section 10).
- The meaning of `UNSUPPORTED_TYPE`, `MALFORMED_FILE`, `ENCRYPTED_PDF`, `SCANNED_PDF`, `TOO_MUCH_TEXT`, `ARCHIVE_TOO_LARGE`, `ARCHIVE_UNSAFE` and `TRACKED_CHANGES_PRESENT` (section 9), the PDF content budget (section 11), and the `id` of a footnote or endnote in the locator (4.3).
- The PDF locator and every DOCX locator (4.3), header, footer and endnote reading (4.3), and the page-number rule (section 5).
- The triggers of `partial` (section 6), DOCX wrappers and text boxes (3.4), structure levels, ranges and acceptance (7.2 and 7.4).

## 15. To agree

State on 30 October 2026, read from Tanishq's code in `ml/clauseanchor_core` and from `docs/ml/RealAnalyzer.md`. The answers change no parser output, so they did not move `parser_version`.

1. The separators and offsets in section 3, which the core reads without change. **Answered.** The core takes `source_text` as it is and never cleans or reflows it. Every span is a code point slice of that text, with `end` exclusive.
2. How the core treats `decorations` (mask them) and `partial` (report "not checked", never "not found"). **Answered.** `AnalysisContext` still has no field for `decorations`. `context_from_parsed_document` adds one `StructureNode(kind="decoration")` for each `[start, end]` range instead, so contract 2.0 does not change. For model input the core blanks the non-whitespace characters in those ranges, omits any candidate that crosses one and marks that search incomplete. A partial parse also marks it incomplete. A processed category comes back `abstained` and never `absent`.
3. The shape of `name_span` in section 8. **Built as 1.3.0 in part 2-0C.** Tanishq has not objected, and a test shows that `context_from_parsed_document` accepts party nodes unchanged. His word on the shape is still open.
4. Which ceilings in section 12 the core wants a warning for. Each one needs a signal the parser does not have today. **Open.**
5. What `AnalysisContext.parser_complete` and `warnings` must hold. **Answered.** The bridge sets `parser_complete` to `not coverage.partial` and `warnings` to the warning codes, which is what the backend planned (`Phases.md`, 2-D). The core keeps the codes. A warning alone does not mean omitted text, and `coverage.partial` decides whether the parse is complete.
6. Spans, added on 30 October 2026. **Answered.** The core stays single-span per finding (`ClauseFinding.span`). The disjoint decoder can return several findings for one category, each with its own span, and the core does not merge them. How an annotation that joins several spans into one finding is grouped and scored stays open (`AnnotationGuidelines.md`, section 9).

`docs/ml/Interface.md` is corrected on parser nodes. It now says a node adds label, level and text, and that page, bounding box and locator belong to blocks, which matches sections 4 and 7.
