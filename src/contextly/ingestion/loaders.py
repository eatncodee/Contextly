"""Load PDF, DOCX, TXT, and Markdown into pages of plain text."""

from __future__ import annotations

import io
from collections.abc import Iterator
from itertools import groupby
from pathlib import Path

from docx import Document
from docx.document import Document as DocxDocument
from docx.table import _Cell
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

from contextly.domain import LoadedDocument, Page
from contextly.text import sha256_text

SUPPORTED = {".pdf", ".docx", ".txt", ".md", ".markdown"}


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
        document = Document(io.BytesIO(content))
    except Exception as exc:
        raise UnreadableFile(f"Error processing DOCX: {exc}") from exc
    return "\n".join(_docx_lines(document)).strip()


def _docx_lines(container: DocxDocument | _Cell) -> Iterator[str]:
    for block in container.iter_inner_content():
        if isinstance(block, Paragraph):
            yield block.text
            continue
        for row in block.rows:
            # A merged cell is listed once for every column it covers.
            cells = [cell for _, (cell, *_rest) in groupby(row.cells, key=lambda cell: cell._tc)]
            # The leading bar keeps the chunker from taking a row for a heading.
            yield f"| {' | '.join(' '.join(' '.join(_docx_lines(cell)).split()) for cell in cells)} |"


def _txt_text(content: bytes) -> str:
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UnreadableFile(f"Error processing text file: {exc}") from exc
