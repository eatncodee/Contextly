"""Data records passed between ingestion, retrieval, and evaluation."""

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

    @property
    def citation(self) -> str:
        source = self.metadata.get("source", "")
        section = self.metadata.get("section_path", "")
        index = self.metadata.get("chunk_index", "")
        return f"{source} | {section} | {index}"


@dataclass
class IngestReport:
    sources: list[str]
    chunks_written: int
    embedding_provider: str
    chunker: str = "section"


@dataclass
class GenerationResult:
    question: str
    answer: str
    chunks: list[RetrievedChunk]
    filters: dict[str, str | int | float | bool | list[str]]
    generator: str
    rewrites: list[str] = field(default_factory=list)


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
