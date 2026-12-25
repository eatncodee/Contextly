"""Load PDF, DOCX, TXT, and Markdown into pages of plain text."""

from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from docx import Document
from docx.oxml.ns import qn
from pypdf import PdfReader

from contextly.domain import LoadedDocument, Page
from contextly.text import sha256_text

SUPPORTED = {".pdf", ".docx", ".txt", ".md", ".markdown"}

_DOCX_WRAPPERS = {
    qn(f"w:{name}")
    for name in ("sdt", "sdtContent", "ins", "moveTo", "hyperlink", "smartTag", "customXml", "fldSimple", "bdo", "dir")
}
# A merged cell is repeated on each row it covers, so that every row makes sense
# alone. Longer text is not: a small file could otherwise grow without limit.
MAX_REPEATED_CELL = 200


class UnsupportedFileType(ValueError):
    pass


class UnreadableFile(ValueError):
    """The bytes are not a valid file of their type. Trying again cannot help."""


class NoText(ValueError):
    """The file is valid, but holds nothing to index."""


class InvalidFilename(ValueError):
    pass


# The usual limit of a file system. Longer names also do not fit a Postgres index entry.
MAX_FILENAME_BYTES = 255


def check_filename(name: str) -> None:
    if len(name.encode("utf-8", "surrogatepass")) > MAX_FILENAME_BYTES:
        raise InvalidFilename(f"The filename is longer than {MAX_FILENAME_BYTES} bytes.")
    if any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in name):
        raise InvalidFilename("The filename contains control characters.")


def document_id(source: str) -> str:
    """Stable id for a source name. Logs carry this instead of the filename."""
    return sha256_text(source)[:16]


def file_type_for(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".markdown":
        return "md"
    if suffix not in SUPPORTED:
        raise UnsupportedFileType(
            f"Unsupported file type '{suffix}'. Supported: PDF, DOCX, TXT, MD."
        )
    return suffix.lstrip(".")


def load_bytes(filename: str, content: bytes) -> LoadedDocument:
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        pages = _pdf_pages(content)
        kind = "pdf"
    elif suffix == ".docx":
        pages = [Page(number=1, text=_docx_text(content))]
        kind = "docx"
    elif suffix in {".txt", ".md", ".markdown"}:
        pages = [Page(number=1, text=_txt_text(content))]
        kind = "md" if suffix in {".md", ".markdown"} else "txt"
    else:
        raise UnsupportedFileType(
            f"Unsupported file type '{suffix}'. Supported: PDF, DOCX, TXT, MD."
        )
    # Postgres text cannot hold NUL, and PDFs do contain it.
    pages = [Page(number=page.number, text=page.text.replace("\0", "")) for page in pages]
    source = Path(filename).name
    return LoadedDocument(
        source=source,
        doc_id=document_id(source),
        file_type=kind,
        pages=pages,
    )


def load_document(path: Path, source: str | None = None) -> LoadedDocument:
    document = load_bytes(path.name, path.read_bytes())
    source_name = source or path.name
    return LoadedDocument(
        source=source_name,
        doc_id=document_id(source_name),
        file_type=document.file_type,
        pages=document.pages,
    )


def load_path(path: Path) -> list[tuple[Path, str]]:
    """Return files under `path` with a stable source name."""
    path = path.expanduser().resolve()
    if path.is_file():
        file_type_for(path)
        return [(path, path.name)]
    if not path.is_dir():
        raise FileNotFoundError(path)
    found: list[tuple[Path, str]] = []
    for file_path in sorted(path.rglob("*")):
        if not file_path.is_file():
            continue
        if file_path.suffix.lower() not in SUPPORTED:
            continue
        source = file_path.relative_to(path).as_posix()
        found.append((file_path, source))
    return found


def _pdf_pages(content: bytes) -> list[Page]:
    try:
        reader = PdfReader(io.BytesIO(content))
    except Exception as exc:
        raise UnreadableFile(f"Error processing PDF: {exc}") from exc
    pages: list[Page] = []
    try:
        for index, page in enumerate(reader.pages, start=1):
            pages.append(Page(number=index, text=(page.extract_text() or "").strip()))
    except Exception as exc:
        raise UnreadableFile(f"Error processing PDF: {exc}") from exc
    return pages or [Page(number=1, text="")]


def _docx_text(content: bytes) -> str:
    try:
        return "\n".join(_docx_lines(Document(io.BytesIO(content)).element.body)).strip()
    except Exception as exc:
        raise UnreadableFile(f"Error processing DOCX: {exc}") from exc


def _docx_lines(container: Any, nested: bool = False) -> Iterator[str]:
    for block in _unwrapped(container):
        if block.tag == qn("w:p"):
            yield "".join(run.text for run in _unwrapped(block) if run.tag == qn("w:r"))
        elif block.tag == qn("w:tbl"):
            yield from _table_lines(block, nested)


def _table_lines(table: Any, nested: bool) -> Iterator[str]:
    # Not `row.cells` from python-docx: on tall merged cells it takes minutes, and
    # then raises.
    above: dict[int, str] = {}
    for row in _unwrapped(table):
        if row.tag != qn("w:tr"):
            continue
        cells: list[str] = []
        merged: dict[int, str] = {}
        column = _number(row, "w:trPr", "w:gridBefore", default=0)
        for cell in _unwrapped(row):
            if cell.tag != qn("w:tc"):
                continue
            text = " ".join(_docx_lines(cell, nested=True))
            if not nested:  # once, not again at every level of nesting
                text = " ".join(text.split())
            merge = _property(cell, "w:tcPr", "w:vMerge")
            if merge is not None:
                if merge.get(qn("w:val"), "continue") == "continue":
                    text = above.get(column, text)
                merged[column] = text if len(text) <= MAX_REPEATED_CELL else ""
            cells.append(text)
            column += _number(cell, "w:tcPr", "w:gridSpan", default=1)
        above = merged
        if any(map(str.strip, cells)):
            # The leading bar keeps the chunker from taking a row for a heading.
            yield f"| {' | '.join(cells)} |"


def _property(element: Any, group: str, name: str) -> Any:
    properties = element.find(qn(group))
    return None if properties is None else properties.find(qn(name))


def _number(element: Any, group: str, name: str, default: int) -> int:
    found = _property(element, group, name)
    value = "" if found is None else found.get(qn("w:val"), "")
    return int(value) if value.isdecimal() else default


def _is_filler(control: Any) -> bool:
    """A table of contents, which repeats the headings, or the prompt of an empty form field."""
    gallery = control.find(f"{qn('w:sdtPr')}/{qn('w:docPartObj')}/{qn('w:docPartGallery')}")
    if gallery is not None and gallery.get(qn("w:val")) == "Table of Contents":
        return True
    return _property(control, "w:sdtPr", "w:showingPlcHdr") is not None


def _unwrapped(element: Any) -> Iterator[Any]:
    """Children of a DOCX element, looking inside content controls and accepted changes."""
    for child in element:
        if child.tag == qn("w:sdt") and _is_filler(child):
            continue
        if child.tag in _DOCX_WRAPPERS:
            yield from _unwrapped(child)
        else:
            yield child


def _txt_text(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UnreadableFile(f"Error processing text file: {exc}") from exc
