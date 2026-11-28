"""HTTP API over the same ingestion and generation path as the CLI."""

from __future__ import annotations

import logging
import tempfile
import uuid
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.indexing.filters import MetadataFilter
from contextly.ingestion.loaders import UnsupportedFileType
from contextly.resilience import TokenBucket
from contextly.security import KeyRing, Principal

logger = logging.getLogger(__name__)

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
    keys = KeyRing.from_file(rag.settings.api_keys_file) if rag.settings.api_keys_file else None
    if keys is None:
        logger.warning("API_KEYS_FILE is not set: every request runs as the anonymous public tenant")
    limiter = TokenBucket(rate=rag.settings.rate_limit_per_minute / 60, capacity=rag.settings.rate_limit_per_minute)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        request.state.request_id = request_id
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > rag.settings.max_upload_bytes:
            return JSONResponse({"detail": "request body too large"}, status_code=413, headers={"x-request-id": request_id})
        caller = request.headers.get("x-api-key") or (request.client.host if request.client else "unknown")
        limited = request.url.path not in {"/health", "/"} and not request.url.path.startswith("/static")
        if limited and not limiter.allow(caller):
            return JSONResponse({"detail": "rate limit exceeded"}, status_code=429, headers={"x-request-id": request_id})
        response = await call_next(request)
        response.headers["x-request-id"] = request_id
        return response

    def principal(request: Request) -> Principal:
        if keys is None:
            return Principal(can_write=True)
        found = keys.resolve(request.headers.get("x-api-key"))
        if found is None:
            raise HTTPException(status_code=401, detail="missing or unknown API key")
        return found

    def writer(caller: Principal = Depends(principal)) -> Principal:
        if not caller.can_write:
            raise HTTPException(status_code=403, detail="this API key cannot modify the index")
        return caller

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
    def documents(caller: Principal = Depends(principal)) -> dict:
        listed = rag.store.list_sources(tenant=caller.tenant)
        return {"documents": listed, "chunks": sum(int(row["chunks"]) for row in listed)}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    @app.post("/ingest")
    async def ingest(
        file: UploadFile = File(...),
        acl: str = Form("*"),
        caller: Principal = Depends(writer),
    ) -> dict:
        name = Path(file.filename or "upload.txt").name
        content = await file.read(rag.settings.max_upload_bytes + 1)
        if len(content) > rag.settings.max_upload_bytes:
            raise HTTPException(status_code=413, detail="file too large")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp) / name
                dest.write_bytes(content)
                report = rag.ingest(dest, tenant=caller.tenant, acl=[part for part in acl.split(",") if part.strip()])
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
            "tenant": report.tenant,
            "failed": report.failed,
        }

    @app.post("/query")
    def query(body: QueryRequest, request: Request, caller: Principal = Depends(principal)) -> dict:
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
            principal=caller,
            request_id=request.state.request_id,
        )
        return {
            "request_id": request.state.request_id,
            "answer": result.answer,
            "warnings": result.warnings,
            "timings_ms": result.timings_ms,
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
    def evaluate(body: EvalRequest, caller: Principal = Depends(principal)) -> dict:
        result = rag.query(
            body.question,
            filters=MetadataFilter(
                source=body.source,
                file_type=body.file_type,
                section=body.section,
            ),
            top_k=body.top_k,
            principal=caller,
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

    @app.delete("/documents/{source:path}")
    def delete_source(source: str, caller: Principal = Depends(writer)) -> dict:
        rag.delete_source(source, principal=caller)
        return {"message": f"Deleted chunks for {source}", "tenant": caller.tenant}

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
