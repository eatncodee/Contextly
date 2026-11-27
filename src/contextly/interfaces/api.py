"""HTTP API over the same ingestion and generation path as the CLI."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.indexing.filters import MetadataFilter
from contextly.ingestion.loaders import UnsupportedFileType

WEB_DIR = Path(__file__).resolve().parent / "web"


class QueryRequest(BaseModel):
    question: str
    top_k: int | None = None
    source: str | None = None
    file_type: str | None = None
    section: str | None = None
    section_level_max: int | None = None
    page_min: int | None = None
    page_max: int | None = None


class EvalRequest(BaseModel):
    question: str
    ground_truth: str | None = None
    relevant_section: str | None = None
    source: str | None = None
    section: str | None = None
    file_type: str | None = None
    top_k: int | None = None
    evaluator: Literal["heuristic", "ragas"] = "heuristic"


def create_app(settings: Settings | None = None, rag: ProductionRAG | None = None) -> FastAPI:
    rag = rag or ProductionRAG(settings)
    app = FastAPI(title="Contextly", version="0.1.0")
    app.state.rag = rag

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "chunks": rag.store.count(),
            "embedding_provider": rag.embedder.name,
            "vector_store": rag.settings.resolved_vector_store(),
            "chunker": rag.settings.chunker,
        }

    @app.get("/documents")
    def documents() -> dict:
        return {"documents": rag.store.list_sources(), "chunks": rag.store.count()}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    @app.post("/ingest")
    async def ingest(file: UploadFile = File(...)) -> dict:
        name = Path(file.filename or "upload.txt").name
        content = await file.read()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp) / name
                dest.write_bytes(content)
                report = rag.ingest(dest)
        except UnsupportedFileType as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "message": "File ingested",
            "filename": name,
            "chunks_written": report.chunks_written,
            "chunker": report.chunker,
            "embedding_provider": report.embedding_provider,
        }

    @app.post("/query")
    def query(body: QueryRequest) -> dict:
        result = rag.query(
            body.question,
            filters=MetadataFilter(
                source=body.source,
                file_type=body.file_type,
                section=body.section,
                section_level_max=body.section_level_max,
                page_min=body.page_min,
                page_max=body.page_max,
            ),
            top_k=body.top_k,
        )
        return {
            "answer": result.answer,
            "generator": result.generator,
            "pipeline": result.pipeline,
            "rewrites": result.rewrites,
            "filters": result.filters,
            "citations": [citation.as_dict() for citation in result.citations],
            "chunks": [
                {
                    "id": chunk.id,
                    "score": chunk.score,
                    "rerank_score": chunk.rerank_score,
                    "citation": chunk.citation,
                    "metadata": chunk.metadata,
                    "text": chunk.text,
                }
                for chunk in result.chunks
            ],
        }

    @app.post("/evaluate")
    def evaluate(body: EvalRequest) -> dict:
        result = rag.query(
            body.question,
            filters=MetadataFilter(
                source=body.source,
                file_type=body.file_type,
                section=body.section,
            ),
            top_k=body.top_k,
        )
        report = rag.evaluate_result(
            result,
            ground_truth=body.ground_truth,
            relevant_section=body.relevant_section,
            evaluator=body.evaluator,
        )
        return {
            "answer": result.answer,
            "citations": [citation.as_dict() for citation in result.citations],
            "faithfulness": report.faithfulness,
            "answer_relevance": report.answer_relevance,
            "context_precision": report.context_precision,
            "context_recall": report.context_recall,
            "retrieval_hit_rate": report.retrieval_hit_rate,
            "composite": report.composite,
            "notes": report.notes,
        }

    @app.delete("/documents/{source}")
    def delete_source(source: str) -> dict:
        rag.store.delete_source(source)
        return {"message": f"Deleted chunks for {source}", "count": rag.store.count()}

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
