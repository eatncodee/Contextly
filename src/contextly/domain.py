"""Records passed between ingestion, retrieval, and evaluation.

These are the nouns of the system. This module does not load files, embed
text, or query an index.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Page:
    number: int
    text: str


@dataclass
class LoadedDocument:
    source: str
    doc_id: str
    file_type: str
    pages: list[Page]

    @property
    def text(self) -> str:
        return "\n".join(page.text for page in self.pages)


@dataclass
class Chunk:
    id: str
    text: str
    body: str
    metadata: dict[str, str | int | float | bool | list[str]]


@dataclass
class RetrievedChunk:
    id: str
    text: str
    metadata: dict[str, str | int | float | bool | list[str]]
    score: float
    rerank_score: float | None = None
    signals: dict[str, float] = field(default_factory=dict)

    @property
    def citation(self) -> str:
        source = self.metadata.get("source", "")
        section = self.metadata.get("section_path", "")
        index = self.metadata.get("chunk_index", "")
        return f"{source} | {section} | {index}"


@dataclass
class Citation:
    """Proof for one chunk that a RAG answer actually used."""

    chunk_id: str
    label: str
    source: str
    section_path: str
    section_title: str
    chunk_index: int
    page_start: int
    page_end: int
    text: str
    score: float
    rerank_score: float | None = None

    @classmethod
    def from_chunk(cls, chunk: RetrievedChunk) -> Citation:
        meta = chunk.metadata
        return cls(
            chunk_id=chunk.id,
            label=chunk.citation,
            source=str(meta.get("source", "")),
            section_path=str(meta.get("section_path", "")),
            section_title=str(meta.get("section_title", "")),
            chunk_index=_as_int(meta.get("chunk_index")),
            page_start=_as_int(meta.get("page_start")),
            page_end=_as_int(meta.get("page_end")),
            text=_passage(chunk.text),
            score=chunk.score,
            rerank_score=chunk.rerank_score,
        )

    def as_dict(self) -> dict[str, str | int | float | None]:
        return {
            "chunk_id": self.chunk_id,
            "label": self.label,
            "source": self.source,
            "section_path": self.section_path,
            "section_title": self.section_title,
            "chunk_index": self.chunk_index,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "text": self.text,
            "score": self.score,
            "rerank_score": self.rerank_score,
        }


class IncompleteCorpus(RuntimeError):
    """Some files of a corpus could not be indexed."""


@dataclass
class IngestReport:
    sources: list[str]
    chunks_written: int
    embedding_provider: str
    chunker: str = "section"
    tenant: str = "public"
    failed: list[dict[str, str]] = field(default_factory=list)
    superseded: list[str] = field(default_factory=list)  # a later upload or delete won

    def whole(self) -> IngestReport:
        """This report, or an error when a file is missing. Scores on part of a corpus mislead."""
        if self.failed:
            raise IncompleteCorpus("; ".join(f"{item['source']}: {item['error']}" for item in self.failed))
        return self


@dataclass
class GenerationResult:
    question: str
    answer: str
    chunks: list[RetrievedChunk]
    filters: dict[str, str | int | float | bool | list[str]]
    generator: str
    rewrites: list[str] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)
    pipeline: dict[str, str] = field(default_factory=dict)
    timings_ms: dict[str, float] = field(default_factory=dict)
    candidates: int = 0
    warnings: list[str] = field(default_factory=list)
    candidate_pool: list[RetrievedChunk] = field(default_factory=list, repr=False)


def _as_int(value: object) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip()
    return int(text) if text.isdigit() else 0


def _passage(text: str) -> str:
    if text.startswith("[") and "]\n" in text[:300]:
        return text.split("]\n", 1)[1]
    return text


@dataclass
class EvalSample:
    question: str
    answer: str
    contexts: list[str]
    ground_truth: str | None = None
    relevant_chunk_ids: list[str] = field(default_factory=list)
    retrieved_chunk_ids: list[str] = field(default_factory=list)
    relevant_section: str | None = None
    retrieved_sections: list[str] = field(default_factory=list)


@dataclass
class EvalReport:
    faithfulness: float
    answer_relevance: float
    context_precision: float
    context_recall: float | None
    retrieval_hit_rate: float | None
    composite: float
    notes: list[str] = field(default_factory=list)
