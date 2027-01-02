"""Split a loaded document on section boundaries, then on size."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from contextly.domain import Chunk, LoadedDocument
from contextly.text import sha256_text

_MARKDOWN = re.compile(r"^(#{1,6})\s+(\S.*)$")
_NUMBERED = re.compile(r"^(\d+(?:\.\d+)*)(?:[.)])?\s+(\S.{0,120})$")
_ALL_CAPS = re.compile(r"^[A-Z][A-Z0-9][A-Z0-9 \-:&/]{2,70}$")
_PAGE = re.compile(r"^@@PAGE:(\d+)@@$")
_FENCE = re.compile(r"^\s*((?:[-*+]|\d+[.)])\s+)?(`{3,}(?=[^`]*$)|~{3,})\s*(.*)$")
MAX_HEADING = 200


@dataclass
class _Section:
    title: str
    level: int
    path: str
    body: str
    char_start: int
    page_start: int
    page_end: int


@dataclass
class _Heading:
    level: int
    title: str


def chunk_document(
    document: LoadedDocument,
    chunk_size: int = 800,
    chunk_overlap: int = 120,
    ingested_at: str | None = None,
    chunker: str = "section",
) -> list[Chunk]:
    """Chunk `document` without crossing section boundaries.

    `chunk_size` and `chunk_overlap` are character counts. Overlap is taken
    from inside the same section. `ingested_at` defaults to the current UTC
    time and can be passed in tests so metadata stays stable.
    """
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap must be >= 0 and smaller than chunk_size")

    stamped = ingested_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    sections = _sections(document)
    chunks: list[Chunk] = []
    for section in sections:
        pieces = _split_section(section.body, chunk_size, chunk_overlap)
        for index_in_section, (body, local_start, local_end) in enumerate(pieces):
            contextual = f"[{section.path}]\n{body}"
            chunk_index = len(chunks)
            chunk_id = (
                f"{document.doc_id}:{chunk_index}:{sha256_text(contextual)[:12]}"
            )
            metadata: dict[str, str | int | float | bool | list[str]] = {
                "source": document.source,
                "doc_id": document.doc_id,
                "file_type": document.file_type,
                "section_title": section.title,
                "section_path": section.path,
                "section_titles": _section_keys(section.path),
                "section_level": section.level,
                "chunk_index": chunk_index,
                "chunk_in_section": index_in_section,
                "section_chunk_count": len(pieces),
                "char_start": section.char_start + local_start,
                "char_end": section.char_start + local_end,
                "page_start": section.page_start,
                "page_end": section.page_end,
                "token_estimate": max(1, len(body) // 4),
                "content_hash": sha256_text(contextual),
                "ingested_at": stamped,
                "chunker": chunker,
                "spans_sections": False,
            }
            chunks.append(
                Chunk(id=chunk_id, text=contextual, body=body, metadata=metadata)
            )
    return chunks


def _sections(document: LoadedDocument) -> list[_Section]:
    marked = _marked_text(document)
    lines = marked.splitlines()
    code = _code_lines(lines, markdown=document.file_type == "md")
    stack: list[_Heading] = []
    sections: list[_Section] = []
    paths: set[str] = set()
    current_title = "Document"
    current_level = 0
    current_path = "Document"
    buffer: list[str] = []
    char_cursor = 0
    section_start = 0
    page = document.pages[0].number if document.pages else 1
    page_start = page
    page_end = page

    def flush(next_level: int = 0) -> None:
        nonlocal buffer, section_start, page_start, page_end, char_cursor
        body = "\n".join(buffer).strip()
        buffer = []
        if not _has_words(body) and stack and next_level <= current_level and current_path not in paths:
            # No section below carries this heading in its path, so its text would be lost.
            # Once per path, because a page header can repeat on every page.
            if not body:
                page_end = page_start
            body = f"{current_title}\n{body}".strip()
            char_cursor += len(current_title) + 1
        if not body:
            section_start = char_cursor
            page_start = page
            page_end = page
            return
        paths.add(current_path)
        sections.append(
            _Section(
                title=current_title,
                level=current_level,
                path=current_path,
                body=body,
                char_start=section_start,
                page_start=page_start,
                page_end=page_end,
            )
        )
        section_start = char_cursor
        page_start = page
        page_end = page

    index = 0
    while index < len(lines):
        raw = lines[index]
        page_match = _PAGE.match(raw.strip())
        if page_match:
            page = int(page_match.group(1))
            page_end = page
            index += 1
            continue

        heading = None if code[index] else _heading_at(lines, index)
        if heading is not None and (buffer or stack or heading.level > 0):
            # A heading ends the previous body. Underline headings consume
            # the next line as well.
            flush(heading.level)
            while stack and stack[-1].level >= heading.level:
                stack.pop()
            stack.append(heading)
            current_title = heading.title
            current_level = heading.level
            current_path = " > ".join(item.title for item in stack)
            section_start = char_cursor
            page_start = page
            page_end = page
            if index + 1 < len(lines) and _is_underline(lines[index + 1]) and not raw.startswith("#"):
                index += 2
            else:
                index += 1
            continue

        if raw.strip():
            if not buffer:
                section_start = char_cursor
                page_start = page
            buffer.append(raw.strip())
            char_cursor += len(raw.strip()) + 1
            page_end = page
        index += 1

    flush()
    return sections


def _marked_text(document: LoadedDocument) -> str:
    parts: list[str] = []
    for page in document.pages:
        parts.append(f"@@PAGE:{page.number}@@")
        parts.append(page.text)
    return "\n".join(parts)


def _code_lines(lines: list[str], markdown: bool) -> bytearray:
    """Flags the lines in fenced code blocks, where `# text` is a comment.

    A fence that is never closed opens nothing. Markdown would run it to the end
    of the document, and one stray fence would then hide every later heading.
    """
    code = bytearray(len(lines))
    start, opening = 0, ""
    for index, line in enumerate(lines):
        fence = _FENCE.match(line)
        if fence is None:
            continue
        bullet, marks, info = fence.groups()
        if marks[0] == "~" and not markdown:
            continue  # a separator in plain text
        opens = bool(bullet or info)
        if not opening or (opens and marks.startswith(opening)):
            start, opening = index, marks
        elif marks.startswith(opening):
            code[start : index + 1] = b"\1" * (index + 1 - start)
            opening = ""
    return code


def _heading_at(lines: list[str], index: int) -> _Heading | None:
    line = lines[index].strip()
    if not _has_words(line) or line.startswith("|") or _PAGE.match(line):
        return None
    # Every chunk of a section repeats its heading.
    if len(line) > MAX_HEADING:
        return None
    markdown = _MARKDOWN.match(line)
    if markdown:
        return _Heading(level=len(markdown.group(1)), title=markdown.group(2).strip())
    numbered = _NUMBERED.match(line)
    if numbered and _looks_like_title(numbered.group(2)) and _followed_by_blank(lines, index):
        level = numbered.group(1).count(".") + 1
        title = f"{numbered.group(1)} {numbered.group(2).strip()}"
        return _Heading(level=level, title=title)
    if index + 1 < len(lines) and _is_underline(lines[index + 1]) and _looks_like_title(line):
        level = 1 if lines[index + 1].strip().startswith("=") else 2
        return _Heading(level=level, title=line)
    if _ALL_CAPS.match(line) and len(line.split()) <= 8:
        return _Heading(level=1, title=line.strip())
    return None


def parse_sections(document: LoadedDocument) -> list[_Section]:
    """Heading spans for this document. Empty sections are already dropped."""
    return _sections(document)


def section_keys(path: str) -> list[str]:
    return _section_keys(path)


def _section_keys(path: str) -> list[str]:
    keys: list[str] = []
    for part in path.split(">"):
        title = part.strip().lower()
        if title and title not in keys:
            keys.append(title)
    return keys


def _has_words(text: str) -> bool:
    return any(map(str.isalnum, text))


def _followed_by_blank(lines: list[str], index: int) -> bool:
    return index + 1 >= len(lines) or not lines[index + 1].strip()


def _is_underline(line: str) -> bool:
    stripped = line.strip()
    return len(stripped) >= 3 and (set(stripped) == {"="} or set(stripped) == {"-"})


def _looks_like_title(text: str) -> bool:
    words = text.split()
    if not words or len(words) > 12 or len(text) > 80:
        return False
    return not text.endswith((".", ",", ";"))


def _split_section(text: str, chunk_size: int, chunk_overlap: int) -> list[tuple[str, int, int]]:
    if len(text) <= chunk_size:
        return [(text, 0, len(text))]

    spans: list[tuple[str, int, int]] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + chunk_size)
        if end < len(text):
            window = text[start:end]
            break_at = max(
                window.rfind(". "),
                window.rfind("? "),
                window.rfind("! "),
                window.rfind("\n"),
            )
            if break_at >= chunk_size // 2:
                end = start + break_at + 1
        piece = text[start:end].strip()
        if piece:
            leading = len(text[start:end]) - len(text[start:end].lstrip())
            body_start = start + leading
            body_end = body_start + len(piece)
            spans.append((piece, body_start, body_end))
        if end >= len(text):
            break
        next_start = max(end - chunk_overlap, start + 1)
        start = next_start
    return spans
