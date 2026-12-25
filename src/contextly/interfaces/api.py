"""HTTP API over the same ingestion and generation path as the CLI."""

from __future__ import annotations

import re
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import psycopg
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.indexing.base import SourceForbidden
from contextly.indexing.filters import PUBLIC_ACL, MetadataFilter
from contextly.ingestion.loaders import InvalidFilename, UnsupportedFileType
from contextly.jobs.base import ERROR_MESSAGES, QueueFull, QueueUnavailable
from contextly.logs import bind, get_logger, log_context
from contextly.rate_limit import Limiter, build_limiters
from contextly.resilience import TokenBucket, TransientError
from contextly.security import KeyRing, Principal

logger = get_logger(__name__)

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

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        await run_in_threadpool(rag.close)

    app = FastAPI(title="Contextly", version="0.1.0", lifespan=lifespan)
    app.state.rag = rag
    queue_name = rag.jobs.name  # opened here so a wrong setting stops the server, not the first upload
    keys = KeyRing.from_file(rag.settings.api_keys_file) if rag.settings.api_keys_file else None
    if keys is None:
        logger.warning("auth.disabled", reason="api_keys_file_unset", tenant=Principal().tenant)
    limit = rag.settings.rate_limit_per_minute
    # Following a job takes many cheap reads, which should not use up the caller's request limit.
    limiters = build_limiters(rag.settings, requests=limit, polls=limit * 10)
    limiter, poll_limiter = limiters["requests"], limiters["polls"]
    # Bodies are parsed before the per-key limit runs, so requests that will
    # fail auth get a cheap per-IP bucket here first. Valid keys skip it; their
    # per-key bucket in `principal` still applies after auth.
    # Always in memory: it runs on the event loop, and must stay cheap when the
    # server is overloaded. The shared limit still applies after it.
    pre_limiter = TokenBucket(limit / 60, limit)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > rag.settings.max_upload_bytes:
            bind(reason="body_too_large")
            return JSONResponse({"detail": "request body too large"}, status_code=413)
        address = f"ip:{request.client.host if request.client else 'unknown'}"
        resolved = keys.resolve(request.headers.get("x-api-key")) if keys is not None else None
        request.state.key_principal = resolved
        carries_body = request.method in {"POST", "PUT", "PATCH"}
        if carries_body and resolved is None and not pre_limiter.allow(address):
            bind(reason="rate_limit_before_auth")
            return JSONResponse({"detail": "rate limit exceeded"}, status_code=429)
        return await call_next(request)

    def principal(request: Request) -> Principal:
        return authenticate(request, limiter)

    def poller(request: Request) -> Principal:
        return authenticate(request, poll_limiter)

    def authenticate(request: Request, allowance: Limiter) -> Principal:
        """Authenticate, then rate-limit: per key after auth, per client IP before it.

        Limiting on the raw header let a caller rotate keys to dodge the limit
        and made key guessing free; failed and anonymous attempts now share
        the client address's bucket.
        """
        address = f"ip:{request.client.host if request.client else 'unknown'}"
        found = (
            Principal(can_write=True)
            if keys is None
            else getattr(request.state, "key_principal", None) or keys.resolve(request.headers.get("x-api-key"))
        )
        bucket = address if found is None or keys is None else f"key:{found.key_digest}"
        if not (limiter if found is None else allowance).allow(bucket):
            bind(reason="rate_limit")
            raise HTTPException(status_code=429, detail="rate limit exceeded")
        if found is None:
            bind(reason="bad_api_key")
            raise HTTPException(status_code=401, detail="missing or unknown API key")
        bind(tenant=found.tenant)
        return found

    def writer(caller: Principal = Depends(principal)) -> Principal:
        if not caller.can_write:
            bind(reason="read_only_key")
            raise HTTPException(status_code=403, detail="this API key cannot modify the index")
        return caller

    @app.exception_handler(TransientError)
    @app.exception_handler(psycopg.OperationalError)
    async def dependency_down(_: Request, exc: Exception) -> JSONResponse:
        # Starlette calls this inside its `except`, so the traceback is there to log.
        logger.exception("dependency.unavailable", error_type=type(exc).__name__)  # noqa: LOG004
        return JSONResponse({"detail": "a service is unavailable; try again later"}, 503, {"retry-after": "30"})

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "embedding_provider": rag.embedder.name,
            "vector_store": rag.settings.resolved_vector_store(),
            "chunker": rag.settings.chunker,
            "job_queue": queue_name,
        }

    @app.get("/documents")
    def documents(caller: Principal = Depends(principal)) -> dict:
        listed = rag.store.list_sources(tenant=caller.tenant, groups=caller.groups)
        return {"documents": listed, "chunks": sum(int(row["chunks"]) for row in listed)}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    @app.post("/ingest", status_code=202)
    async def ingest(
        request: Request,
        response: Response,
        file: UploadFile = File(...),
        acl: str = Form("*"),
        caller: Principal = Depends(writer),
    ) -> dict:
        """Accept an upload and index it in the background. Follow `status_url` for the result."""
        name = Path(file.filename or "upload.txt").name
        content = await file.read(rag.settings.max_upload_bytes + 1)
        if len(content) > rag.settings.max_upload_bytes:
            bind(reason="body_too_large")
            raise HTTPException(status_code=413, detail="file too large")
        groups = [part.strip().lower() for part in acl.split(",") if part.strip()] or [PUBLIC_ACL]
        if keys is not None and not set(groups) <= {PUBLIC_ACL, *caller.groups}:
            bind(reason="acl_not_allowed")
            raise HTTPException(status_code=403, detail="acl may only name your own groups or *")
        writer_groups = caller.groups if keys is not None else None
        try:
            job_id = await run_in_threadpool(
                rag.submit_upload, name, content, caller, groups, writer_groups, request.state.request_id
            )
        except SourceForbidden as exc:
            bind(reason="source_forbidden")
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (UnsupportedFileType, InvalidFilename) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except QueueFull as exc:
            bind(reason="queue_full")
            raise HTTPException(503, "too many uploads are waiting; try again later", {"retry-after": "30"}) from exc
        except QueueUnavailable as exc:
            bind(reason="queue_unavailable")
            raise HTTPException(503, "uploads are unavailable right now; try again later", {"retry-after": "30"}) from exc
        status_url = f"/jobs/{job_id}"
        response.headers["location"] = status_url
        return {"job_id": job_id, "status": "queued", "status_url": status_url, "filename": name}

    @app.get("/jobs/{job_id}")
    def job(job_id: str, caller: Principal = Depends(poller)) -> dict:
        try:
            found = rag.job_status(job_id, caller)
        except QueueUnavailable as exc:
            bind(reason="queue_unavailable")
            raise HTTPException(503, "job status is unavailable right now; try again later", {"retry-after": "5"}) from exc
        if found is None:
            raise HTTPException(status_code=404, detail="no such job")
        return {
            "job_id": found.job_id,
            "status": found.status,
            "filename": found.source,
            "attempts": found.attempts,
            "outcome": found.outcome,
            "chunks_written": found.chunks_written,
            "error": {"code": found.error_code, "message": ERROR_MESSAGES[found.error_code]} if found.error_code else None,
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
        deleted = rag.delete_source(source, principal=caller)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"no document named {source} in this tenant")
        return {"message": f"Deleted chunks for {source}", "tenant": caller.tenant, "chunks": deleted}

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    app.add_middleware(BodyLimit, max_bytes=rag.settings.max_upload_bytes)
    # Added last so it wraps every layer except Starlette's own 500 handler, which it stands in for.
    app.add_middleware(RequestLog)
    return app


_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
_QUIET_ROUTES = frozenset({"/health", "/static"})


class RequestLog:
    """Give each request an id, put it on every log line and the response, and log the outcome.

    The route template is logged, never the raw path: `/documents/{source}`
    paths contain filenames. A caller's `x-request-id` is kept only when it is
    a short plain token. An unhandled error is answered here, not re-raised, so
    the 500 also carries the id and the server does not log it a second time.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        sent = dict(scope["headers"]).get(b"x-request-id", b"").decode("latin-1")
        request_id = sent if _REQUEST_ID.fullmatch(sent) else uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        started = time.perf_counter()
        status: int | str = "aborted"

        async def tagged_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = {**message, "headers": [*message.get("headers", []), (b"x-request-id", request_id.encode())]}
            await send(message)

        with log_context(request_id=request_id):
            try:
                await self.app(scope, receive, tagged_send)
            except Exception:
                logger.exception("http.failed", method=scope["method"], route=_route(scope))
                if status != "aborted":
                    raise  # the response has started; only closing the connection can signal the failure
                body = b"Internal Server Error"
                headers = [(b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode())]
                await tagged_send({"type": "http.response.start", "status": 500, "headers": headers})
                await tagged_send({"type": "http.response.body", "body": body})
            finally:
                route = _route(scope)
                elapsed = round((time.perf_counter() - started) * 1000, 1)
                if route in _QUIET_ROUTES and status == 200:
                    logger.debug("http.request", method=scope["method"], route=route, status=status, duration_ms=elapsed)
                else:
                    logger.info("http.request", method=scope["method"], route=route, status=status, duration_ms=elapsed)


def _route(scope) -> str:
    route = getattr(scope.get("route"), "path", None)
    if route:
        return str(route)
    return "/static" if scope["path"].startswith("/static/") else "unmatched"


class BodyLimit:
    """Reject request bodies over `max_bytes` while they stream in.

    A Content-Length check alone misses chunked uploads, which the multipart
    parser would otherwise spool to disk in full. Once the limit is crossed
    the app sees a client disconnect, so it stops reading, and whatever it
    tries to send is replaced by a 413.
    """

    def __init__(self, app, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        seen = 0
        too_large = False
        replied = False

        async def limited_receive():
            nonlocal seen, too_large
            if too_large:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.max_bytes:
                    too_large = True
                    bind(reason="body_too_large")
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            nonlocal replied
            if not too_large:
                await send(message)
                return
            if not replied:
                replied = True
                body = b'{"detail":"request body too large"}'
                await send({"type": "http.response.start", "status": 413,
                            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception:
            if not too_large:
                raise
            if not replied:
                await guarded_send({"type": "http.response.start"})
