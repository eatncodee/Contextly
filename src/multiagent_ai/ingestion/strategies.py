"""Pluggable chunkers. Each one returns the same Chunk records as the index.

The default remains the section chunker. Other strategies may cross headings.
`section_path` is the heading that covers the most characters of the chunk,
and `section_titles` lists every heading the chunk touches.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

from multiagent_ai.config import Settings
from multiagent_ai.indexing.embeddings import Embedder, HashEmbedder
from multiagent_ai.ingestion.chunker import (
    _Section,
    chunk_document,
    parse_sections,
    section_keys,
)
from multiagent_ai.models import Chunk, LoadedDocument
from multiagent_ai.textutil import cosine, sentences, sha256_text

_SENTENCE_SPAN = re.compile(r".+?(?:[.!?](?=\s+[A-Z0-9]|$)|\Z)", re.DOTALL)
_SEPARATORS = ("\n\n", "\n", ". ", " ", "")

BUILTIN_CHUNKERS = (
    "fixed",
    "fixed-overlap",
    "section",
    "recursive",
    "semantic",
    "parent-child",
    "agentic",
)


class ChunkingStrategy(Protocol):
    name: str

    def chunk(self, document: LoadedDocument) -> list[Chunk]:
        """Split one loaded document into index records."""


@dataclass
class _Span:
    body: str
    start: int
    end: int
    parent_id: str = ""
    parent_text: str = ""
    proposition_source: str = ""


def register_chunker(
    name: str,
    builder: Callable[[Settings, Embedder], ChunkingStrategy],
) -> None:
    """Add a chunker. `builder` receives settings and the active embedder."""
    key = name.strip().lower()
    if not key:
        raise ValueError("chunker name must not be empty")
    _BUILDERS[key] = builder


def build_chunker(
    name: str,
    settings: Settings,
    embedder: Embedder | None = None,
) -> ChunkingStrategy:
    key = name.strip().lower()
    builder = _BUILDERS.get(key)
    if builder is None:
        known = ", ".join(sorted(_BUILDERS))
        raise ValueError(f"unknown chunker '{name}'. Known chunkers: {known}")
    return builder(settings, embedder or HashEmbedder())


class WindowChunker:
    """Character windows over the concatenated section bodies."""

    def __init__(
        self,
        name: str,
        chunk_size: int,
        chunk_overlap: int,
        ingested_at: str | None = None,
    ) -> None:
        _check_window(chunk_size, chunk_overlap)
        self.name = name
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.ingested_at = ingested_at

    def chunk(self, document: LoadedDocument) -> list[Chunk]:
        text, ranges = _stream(document)
        spans = [
            _Span(body, start, end)
            for body, start, end in _window_spans(text, self.chunk_size, self.chunk_overlap)
        ]
        return _build_chunks(
            document,
            spans,
            ranges,
            chunker=self.name,
            ingested_at=self.ingested_at,
        )


class FixedSizeChunker(WindowChunker):
    def __init__(self, chunk_size: int = 800, ingested_at: str | None = None) -> None:
        super().__init__("fixed", chunk_size, 0, ingested_at)


class FixedOverlapChunker(WindowChunker):
    def __init__(
        self,
        chunk_size: int = 800,
        chunk_overlap: int = 120,
        ingested_at: str | None = None,
    ) -> None:
        if chunk_overlap <= 0:
            raise ValueError("fixed-overlap requires chunk_overlap > 0")
        super().__init__("fixed-overlap", chunk_size, chunk_overlap, ingested_at)


class SectionAwareChunker:
    """Headings are hard boundaries. This is the default chunker."""

    name = "section"

    def __init__(
        self,
        chunk_size: int = 800,
        chunk_overlap: int = 120,
        ingested_at: str | None = None,
    ) -> None:
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.ingested_at = ingested_at

    def chunk(self, document: LoadedDocument) -> list[Chunk]:
        return chunk_document(
            document,
            chunk_size=self.chunk_size,
            chunk_overlap=self.chunk_overlap,
            ingested_at=self.ingested_at,
            chunker=self.name,
        )


class RecursiveChunker:
    """Split on paragraphs, then lines, sentences, words, then characters."""

    name = "recursive"

    def __init__(
        self,
        chunk_size: int = 800,
        chunk_overlap: int = 120,
        ingested_at: str | None = None,
    ) -> None:
        _check_window(chunk_size, chunk_overlap)
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.ingested_at = ingested_at

    def chunk(self, document: LoadedDocument) -> list[Chunk]:
        text, ranges = _stream(document)
        spans = [
            _Span(body, start, end)
            for body, start, end in recursive_spans(text, self.chunk_size, self.chunk_overlap)
        ]
        return _build_chunks(
            document,
            spans,
            ranges,
            chunker=self.name,
            ingested_at=self.ingested_at,
        )


class SemanticChunker:
    """Group sentences until the next sentence is an embedding outlier.

    The breakpoint is a percentile of adjacent cosine distances. Distances
    that are not above the smallest distance do not split, so a uniform
    passage stays together and is then cut by size.
    """

    name = "semantic"

    def __init__(
        self,
        embedder: Embedder,
        chunk_size: int = 800,
        chunk_overlap: int = 120,
        percentile: int = 80,
        ingested_at: str | None = None,
    ) -> None:
        _check_window(chunk_size, chunk_overlap)
        if percentile < 0 or percentile > 100:
            raise ValueError("semantic breakpoint percentile must be between 0 and 100")
        self.embedder = embedder
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.percentile = percentile
        self.ingested_at = ingested_at

    def chunk(self, document: LoadedDocument) -> list[Chunk]:
        text, ranges = _stream(document)
        pieces = _sentence_spans(text)
        spans: list[_Span] = []
        if pieces:
            vectors = self.embedder.embed_documents([body for body, _, _ in pieces])
            distances = [
                1.0 - cosine(vectors[index], vectors[index + 1])
                for index in range(len(vectors) - 1)
            ]
            breaks = _break_after(distances, self.percentile)
            groups: list[list[int]] = [[0]]
            for index in range(len(pieces) - 1):
                if index in breaks:
                    groups.append([index + 1])
                else:
                    groups[-1].append(index + 1)
            for group in groups:
                start = pieces[group[0]][1]
                end = pieces[group[-1]][2]
                piece = text[start:end]
                if len(piece) <= self.chunk_size:
                    body = piece.strip()
                    if body:
                        leading = len(piece) - len(piece.lstrip())
                        spans.append(_Span(body, start + leading, start + leading + len(body)))
                    continue
                for body, local_start, local_end in recursive_spans(
                    piece, self.chunk_size, self.chunk_overlap
                ):
                    spans.append(_Span(body, start + local_start, start + local_end))
        return _build_chunks(
            document,
            spans,
            ranges,
            chunker=self.name,
            ingested_at=self.ingested_at,
        )


class ParentChildChunker:
    """Index small children and keep the parent text on each child.

    Retrieval finds the child. After rerank, the parent replaces the child
    text so the generator sees the wider passage once.
    """

    name = "parent-child"

    def __init__(
        self,
        parent_size: int = 2000,
        child_size: int = 400,
        child_overlap: int = 50,
        ingested_at: str | None = None,
    ) -> None:
        _check_window(parent_size, 0)
        _check_window(child_size, child_overlap)
        if child_size >= parent_size:
            raise ValueError("child_size must be smaller than parent_size")
        self.parent_size = parent_size
        self.child_size = child_size
        self.child_overlap = child_overlap
        self.ingested_at = ingested_at

    def chunk(self, document: LoadedDocument) -> list[Chunk]:
        text, ranges = _stream(document)
        spans: list[_Span] = []
        parents = recursive_spans(text, self.parent_size, 0)
        for index, (parent_body, parent_start, _parent_end) in enumerate(parents):
            parent_id = f"{document.doc_id}:p{index}"
            children = recursive_spans(parent_body, self.child_size, self.child_overlap)
            for body, local_start, local_end in children:
                spans.append(
                    _Span(
                        body,
                        parent_start + local_start,
                        parent_start + local_end,
                        parent_id=parent_id,
                        parent_text=parent_body,
                    )
                )
        return _build_chunks(
            document,
            spans,
            ranges,
            chunker=self.name,
            ingested_at=self.ingested_at,
        )


class AgenticChunker:
    """Split a window into propositions.

    The default extractor is sentence segmentation. A Gemini extractor can
    be passed instead. A `ValueError` from the extractor falls back to
    sentences for that window, and the chunk records which source was used.
    """

    name = "agentic"

    def __init__(
        self,
        extract: Callable[[str], list[str]],
        proposition_source: str,
        window_size: int = 2000,
        ingested_at: str | None = None,
    ) -> None:
        if window_size <= 0:
            raise ValueError("window_size must be positive")
        self.extract = extract
        self.proposition_source = proposition_source
        self.window_size = window_size
        self.ingested_at = ingested_at

    def chunk(self, document: LoadedDocument) -> list[Chunk]:
        text, ranges = _stream(document)
        spans: list[_Span] = []
        for body, start, end in recursive_spans(text, self.window_size, 0):
            source = self.proposition_source
            try:
                facts = [fact.strip() for fact in self.extract(body) if fact and fact.strip()]
            except ValueError:
                facts = []
                source = "sentences"
            if not facts:
                facts = sentences(body) or [body]
                source = "sentences"
            for fact in facts:
                position = body.find(fact)
                if position == -1:
                    spans.append(_Span(fact, start, end, proposition_source=source))
                else:
                    spans.append(
                        _Span(
                            fact,
                            start + position,
                            start + position + len(fact),
                            proposition_source=source,
                        )
                    )
        return _build_chunks(
            document,
            spans,
            ranges,
            chunker=self.name,
            ingested_at=self.ingested_at,
        )


class _GeminiFacts:
    def __init__(self, settings: Settings) -> None:
        from openai import OpenAI

        self._model = settings.chat_model
        self._client = OpenAI(
            api_key=settings.gemini_api_key,
            base_url=settings.gemini_base_url,
        )

    def __call__(self, text: str) -> list[str]:
        response = self._client.chat.completions.create(
            model=self._model,
            temperature=0,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Split the passage into standalone factual sentences. "
                        "Reply with a JSON object {\"facts\": [\"...\"]}. "
                        "Use only words from the passage."
                    ),
                },
                {"role": "user", "content": text},
            ],
        )
        raw = response.choices[0].message.content or ""
        facts = parse_facts(raw)
        if not facts:
            raise ValueError("agentic chunker did not receive a facts array")
        return facts


def parse_facts(raw: str) -> list[str]:
    return _json_strings(raw, "facts")


def recursive_spans(text: str, size: int, overlap: int) -> list[tuple[str, int, int]]:
    """Return stripped `(body, start, end)` spans into `text`."""
    _check_window(size, overlap)
    cuts = _cuts(text, size, _SEPARATORS)
    if overlap and len(cuts) > 1:
        adjusted = [cuts[0]]
        for start, end in cuts[1:]:
            back = max(adjusted[-1][0], start - overlap)
            adjusted.append((back, end))
        cuts = adjusted
    spans: list[tuple[str, int, int]] = []
    for start, end in cuts:
        raw = text[start:end]
        body = raw.strip()
        if not body:
            continue
        leading = len(raw) - len(raw.lstrip())
        body_start = start + leading
        spans.append((body, body_start, body_start + len(body)))
    return spans


def _window_spans(text: str, size: int, overlap: int) -> list[tuple[str, int, int]]:
    if not text:
        return []
    step = size - overlap
    spans: list[tuple[str, int, int]] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        raw = text[start:end]
        body = raw.strip()
        if body:
            leading = len(raw) - len(raw.lstrip())
            body_start = start + leading
            spans.append((body, body_start, body_start + len(body)))
        if end >= len(text):
            break
        start += step
    return spans


def _cuts(text: str, size: int, separators: tuple[str, ...]) -> list[tuple[int, int]]:
    if not text:
        return []
    if len(text) <= size:
        return [(0, len(text))]
    if not separators or separators[0] == "":
        return _hard_cuts(text, size)
    parts = _ranges_split(text, separators[0])
    if len(parts) <= 1:
        return _cuts(text, size, separators[1:])
    cuts: list[tuple[int, int]] = []
    buf_s: int | None = None
    buf_e: int | None = None

    def flush() -> None:
        nonlocal buf_s, buf_e
        if buf_s is None or buf_e is None:
            return
        cuts.extend(_emit(text, buf_s, buf_e, size, separators[1:]))
        buf_s = None
        buf_e = None

    for start, end in parts:
        if end - start > size:
            flush()
            cuts.extend(_emit(text, start, end, size, separators[1:]))
            continue
        if buf_s is None:
            buf_s, buf_e = start, end
            continue
        if end - buf_s <= size:
            buf_e = end
            continue
        flush()
        buf_s, buf_e = start, end
    flush()
    return cuts


def _emit(
    text: str,
    start: int,
    end: int,
    size: int,
    separators: tuple[str, ...],
) -> list[tuple[int, int]]:
    if end <= start:
        return []
    if end - start <= size:
        return [(start, end)]
    return [(start + cut_s, start + cut_e) for cut_s, cut_e in _cuts(text[start:end], size, separators)]


def _hard_cuts(text: str, size: int) -> list[tuple[int, int]]:
    cuts: list[tuple[int, int]] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        cuts.append((start, end))
        if end >= len(text):
            break
        start = end
    return cuts


def _ranges_split(text: str, sep: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    start = 0
    while start < len(text):
        found = text.find(sep, start)
        if found == -1:
            ranges.append((start, len(text)))
            break
        ranges.append((start, found + len(sep)))
        start = found + len(sep)
    return [(left, right) for left, right in ranges if right > left]


def _sentence_spans(text: str) -> list[tuple[str, int, int]]:
    spans: list[tuple[str, int, int]] = []
    for match in _SENTENCE_SPAN.finditer(text):
        raw = match.group(0)
        body = raw.strip()
        if not body:
            continue
        leading = len(raw) - len(raw.lstrip())
        start = match.start() + leading
        spans.append((body, start, start + len(body)))
    if spans or not text.strip():
        return spans
    body = text.strip()
    leading = len(text) - len(text.lstrip())
    return [(body, leading, leading + len(body))]


def _break_after(distances: list[float], percentile: float) -> set[int]:
    if not distances:
        return set()
    threshold = _percentile(distances, percentile)
    floor = min(distances)
    return {
        index
        for index, distance in enumerate(distances)
        if distance >= threshold and distance > floor + 1e-9
    }


def _percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (percentile / 100.0)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return ordered[low] * (1.0 - weight) + ordered[high] * weight


def _stream(document: LoadedDocument) -> tuple[str, list[tuple[int, int, _Section]]]:
    parts: list[str] = []
    ranges: list[tuple[int, int, _Section]] = []
    cursor = 0
    for section in parse_sections(document):
        if parts:
            parts.append("\n\n")
            cursor += 2
        start = cursor
        parts.append(section.body)
        cursor += len(section.body)
        ranges.append((start, cursor, section))
    return "".join(parts), ranges


def _build_chunks(
    document: LoadedDocument,
    spans: list[_Span],
    ranges: list[tuple[int, int, _Section]],
    chunker: str,
    ingested_at: str | None,
) -> list[Chunk]:
    stamped = ingested_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    owners: list[list[_Section]] = [
        _overlapping(span.start, span.end, ranges) for span in spans
    ]
    counts: dict[str, int] = {}
    for sections in owners:
        path = sections[0].path if sections else "Document"
        counts[path] = counts.get(path, 0) + 1
    seen: dict[str, int] = {}
    chunks: list[Chunk] = []
    for index, span in enumerate(spans):
        sections = owners[index]
        if sections:
            owner = sections[0]
            title = owner.title
            level = owner.level
            path = owner.path
            titles: list[str] = []
            for section in sections:
                for key in section_keys(section.path):
                    if key not in titles:
                        titles.append(key)
            page_start = min(section.page_start for section in sections)
            page_end = max(section.page_end for section in sections)
        else:
            title, level, path = "Document", 0, "Document"
            titles = ["document"]
            page = document.pages[0].number if document.pages else 1
            page_start = page_end = page
        in_section = seen.get(path, 0)
        seen[path] = in_section + 1
        contextual = f"[{path}]\n{span.body}"
        chunk_id = f"{document.doc_id}:{index}:{sha256_text(contextual)[:12]}"
        metadata: dict[str, str | int | float | bool | list[str]] = {
            "source": document.source,
            "doc_id": document.doc_id,
            "file_type": document.file_type,
            "section_title": title,
            "section_path": path,
            "section_titles": titles,
            "section_level": level,
            "chunk_index": index,
            "chunk_in_section": in_section,
            "section_chunk_count": counts[path],
            "char_start": span.start,
            "char_end": span.end,
            "page_start": page_start,
            "page_end": page_end,
            "token_estimate": max(1, len(span.body) // 4),
            "content_hash": sha256_text(contextual),
            "ingested_at": stamped,
            "chunker": chunker,
            "spans_sections": len(sections) > 1,
        }
        if span.parent_id:
            metadata["parent_id"] = span.parent_id
            metadata["parent_text"] = span.parent_text
        if span.proposition_source:
            metadata["proposition_source"] = span.proposition_source
        chunks.append(Chunk(id=chunk_id, text=contextual, body=span.body, metadata=metadata))
    return chunks


def _overlapping(
    start: int,
    end: int,
    ranges: list[tuple[int, int, _Section]],
) -> list[_Section]:
    scored: list[tuple[int, int, _Section]] = []
    for left, right, section in ranges:
        overlap = min(end, right) - max(start, left)
        if overlap > 0:
            scored.append((overlap, left, section))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [section for _, _, section in scored]


def _check_window(size: int, overlap: int) -> None:
    if size <= 0:
        raise ValueError("chunk_size must be positive")
    if overlap < 0 or overlap >= size:
        raise ValueError("chunk_overlap must be >= 0 and smaller than chunk_size")


def _json_strings(raw: str, key: str) -> list[str]:
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end <= start:
        return []
    try:
        payload = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return []
    values = payload.get(key, [])
    if not isinstance(values, list):
        return []
    return [item.strip() for item in values if isinstance(item, str) and item.strip()]


def _fixed(settings: Settings, embedder: Embedder) -> ChunkingStrategy:
    return FixedSizeChunker(settings.chunk_size)


def _fixed_overlap(settings: Settings, embedder: Embedder) -> ChunkingStrategy:
    return FixedOverlapChunker(settings.chunk_size, settings.chunk_overlap)


def _section(settings: Settings, embedder: Embedder) -> ChunkingStrategy:
    return SectionAwareChunker(settings.chunk_size, settings.chunk_overlap)


def _recursive(settings: Settings, embedder: Embedder) -> ChunkingStrategy:
    return RecursiveChunker(settings.chunk_size, settings.chunk_overlap)


def _semantic(settings: Settings, embedder: Embedder) -> ChunkingStrategy:
    return SemanticChunker(
        embedder,
        chunk_size=settings.chunk_size,
        chunk_overlap=settings.chunk_overlap,
        percentile=settings.semantic_breakpoint_percentile,
    )


def _parent_child(settings: Settings, embedder: Embedder) -> ChunkingStrategy:
    return ParentChildChunker(
        parent_size=settings.parent_chunk_size,
        child_size=settings.child_chunk_size,
        child_overlap=settings.child_chunk_overlap,
    )


def _agentic(settings: Settings, embedder: Embedder) -> ChunkingStrategy:
    source = settings.agentic_propositions
    if source == "sentences":
        extract: Callable[[str], list[str]] = sentences
    elif source == "gemini":
        if not settings.gemini_api_key:
            raise ValueError("AGENTIC_PROPOSITIONS=gemini requires GEMINI_API_KEY")
        extract = _GeminiFacts(settings)
    else:
        raise ValueError("agentic_propositions must be 'sentences' or 'gemini'")
    return AgenticChunker(
        extract=extract,
        proposition_source=source,
        window_size=settings.parent_chunk_size,
    )


_BUILDERS: dict[str, Callable[[Settings, Embedder], ChunkingStrategy]] = {}
for _name, _builder in (
    ("fixed", _fixed),
    ("fixed-overlap", _fixed_overlap),
    ("section", _section),
    ("recursive", _recursive),
    ("semantic", _semantic),
    ("parent-child", _parent_child),
    ("agentic", _agentic),
):
    register_chunker(_name, _builder)
