"""Structured logging for the whole project.

`get_logger(__name__)` returns an `EventLogger`: a call names one event and
passes facts as keywords, `logger.info("ingest.finished", doc_id=..., chunks=3)`.
`log_context` attaches ids (request, tenant, job) to every line logged inside
it, across threads and tasks that copy the context.

Privacy boundary: logs never hold a question, an answer, document text, a
filename, an API key, or a connection string. Callers must not pass one, and a
second line of defence applies when a line is logged: a field outside `FIELDS` is dropped, a value that is not a short plain
token becomes `<redacted>`, and exceptions are written as type, safe codes, and
code locations, because their messages routinely quote the data that caused
them. Library messages are withheld for the same reason. The opt-in query
audit log (`observability.py`) is the only place query contents go.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, TextIO

type LogValue = str | int | float | bool | None

# Adding a name here is a privacy decision: it must not carry user content.
FIELDS = frozenset(
    {
        "attempt",
        "candidates",
        "chunker",
        "chunk_ms",
        "chunks",
        "cited",
        "doc_id",
        "duration_ms",
        "embed_ms",
        "embedder",
        "error_type",
        "file_type",
        "generate_ms",
        "generator",
        "guard",
        "item_id",
        "job_id",
        "keys",
        "load_ms",
        "method",
        "outcome",
        "pages",
        "planner",
        "profile",
        "questions",
        "reason",
        "refused",
        "request_id",
        "rerank_ms",
        "reranker",
        "retrieve_ms",
        "retriever",
        "route",
        "run_id",
        "sandbox",
        "status",
        "store",
        "tenant",
        "tokens",
        "top_score",
        "write_ms",
    }
)

LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
FORMATS = ("text", "json")

REDACTED = "<redacted>"
_ROOT = "contextly"
_EVENT = re.compile(r"[a-z_]+\.[a-z_]+")
_TOKEN = re.compile(r"(?!.*://)[A-Za-z0-9._:/{}+-]{0,128}")
# Filenames and keys are valid tokens, so the fields most likely to be handed one are narrower.
_SHAPES = {"doc_id": re.compile(r"[0-9a-f]{16}"), "reason": re.compile(r"[A-Za-z_:-]{0,64}")}
# Server lifecycle messages. Nothing in them comes from a request once WebSockets are off (see `serve`).
_TRUSTED_LIBRARIES = frozenset({"uvicorn.error"})
_context: ContextVar[dict[str, LogValue] | None] = ContextVar("contextly_log_context", default=None)


class EventLogger:
    """Named events with keyword facts."""

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger

    def debug(self, event: str, /, **fields: LogValue) -> None:
        self._log(logging.DEBUG, event, fields)

    def info(self, event: str, /, **fields: LogValue) -> None:
        self._log(logging.INFO, event, fields)

    def warning(self, event: str, /, **fields: LogValue) -> None:
        self._log(logging.WARNING, event, fields)

    def error(self, event: str, /, **fields: LogValue) -> None:
        self._log(logging.ERROR, event, fields)

    def exception(self, event: str, /, **fields: LogValue) -> None:
        """Log at ERROR with the exception being handled."""
        self._log(logging.ERROR, event, fields, exc_info=True)

    def _log(self, level: int, event: str, fields: dict[str, LogValue], exc_info: bool = False) -> None:
        if self._logger.isEnabledFor(level):
            # Captured here, not in the formatter, so a handler on another thread sees the caller's ids.
            merged = {**(_context.get() or {}), **_safe(fields)}
            name = event if _EVENT.fullmatch(event) else "log.invalid_event"
            self._logger.log(level, "%s", name, exc_info=exc_info, extra={"event_fields": merged})


def _safe(fields: dict[str, LogValue]) -> dict[str, LogValue]:
    return {name: _safe_value(name, value) for name, value in fields.items() if name in FIELDS}


def _safe_value(name: str, value: LogValue) -> LogValue:
    if not isinstance(value, str) or _SHAPES.get(name, _TOKEN).fullmatch(value):
        return value
    if name == "tenant":
        # Any string is a legal tenant name, and operators need to tell tenants apart.
        return "sha256:" + hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()[:12]
    return REDACTED


def get_logger(name: str) -> EventLogger:
    return EventLogger(logging.getLogger(name))


@contextmanager
def log_context(**fields: LogValue) -> Iterator[None]:
    """Add `fields` to every event logged inside the block. Nested blocks inherit and restore."""
    token = _context.set({**(_context.get() or {}), **_safe(fields)})
    try:
        yield
    finally:
        _context.reset(token)


def bind(**fields: LogValue) -> None:
    """Add `fields` to the enclosing `log_context`, for ids learned part-way through.

    The current dict is updated in place, so a value bound in a worker thread
    that copied the context is visible to the request that started it.
    Outside a `log_context` this does nothing.
    """
    current = _context.get()
    if current is not None:
        current.update(_safe(fields))


def current_request_id() -> str | None:
    value = (_context.get() or {}).get("request_id")
    return value if isinstance(value, str) else None


def configure_logging(level: str = "INFO", fmt: str = "text", stream: TextIO | None = None) -> None:
    """Send every log line to stderr in one format. Calling it again replaces the setup.

    stdout stays reserved for command output, which callers parse as JSON.
    """
    level, fmt = level.strip().upper(), fmt.strip().lower()
    if level not in LEVELS:
        raise ValueError(f"Unknown LOG_LEVEL '{level}'. Use one of: {', '.join(LEVELS)}")
    if fmt not in FORMATS:
        raise ValueError(f"Unknown LOG_FORMAT '{fmt}'. Use one of: {', '.join(FORMATS)}")
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    root = logging.getLogger()
    for old in list(root.handlers):
        if getattr(old, "_contextly", False):
            root.removeHandler(old)
    handler._contextly = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(logging.WARNING)
    logging.getLogger(_ROOT).setLevel(level)
    # RQ describes every job it moves; `job.*` events already say that with ids.
    logging.getLogger("rq").setLevel(logging.WARNING)
    # pypdf warns once per damaged object, so one small upload could write thousands of lines.
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    logging.getLogger("uvicorn.error").addFilter(_no_websocket_advice)
    logging.getLogger("uvicorn").setLevel("INFO" if level == "DEBUG" else level)


def _no_websocket_advice(record: logging.LogRecord) -> bool:
    """Uvicorn suggests installing a WebSocket library on every upgrade request. They are off on purpose."""
    return not str(record.msg).startswith("No supported WebSocket library")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(_payload(record), ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = _payload(record)
        head = f"{payload.pop('timestamp')} {payload.pop('level'):<7} {payload.pop('event')}"
        payload.pop("logger")
        error = payload.pop("error", None)
        # json.dumps quotes and escapes, so a value cannot start a forged line.
        line = " ".join([head, *(f"{key}={_plain(value)}" for key, value in payload.items())])
        if error:
            line += "".join(f"\n  {part['type']} {part['codes'] or ''}\n    " + "\n    ".join(part["stack"]) for part in error)
        return line


def _plain(value: object) -> str:
    text = str(value)
    return text if text and all(ch.isalnum() or ch in "._-/:{}@" for ch in text) else json.dumps(text)


def _payload(record: logging.LogRecord) -> dict[str, Any]:
    ours = record.name == _ROOT or record.name.startswith(f"{_ROOT}.")
    payload: dict[str, Any] = {
        "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
        "level": record.levelname,
        "logger": record.name,
        # Library messages can span lines; one record must stay one line.
        "event": " ".join(record.getMessage().split()) if ours or record.name in _TRUSTED_LIBRARIES else "library.message",
    }
    if payload["event"] == "library.message":
        payload["location"] = f"{_module_path(record.pathname)}:{record.lineno}"
    payload.update(getattr(record, "event_fields", None) or (_context.get() or {}))
    if record.exc_info and record.exc_info[1] is not None:
        payload["error"] = describe_error(record.exc_info[1])
    return payload


def describe_error(exc: BaseException) -> list[dict[str, Any]]:
    """The exception chain, outermost first: type, safe codes, and code locations. Never the message."""
    chain: list[dict[str, Any]] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        codes = {
            name: value
            for name in ("errno", "status_code", "code", "sqlstate")
            if isinstance(value := getattr(current, name, None), int) or (name == "sqlstate" and isinstance(value, str))
        }
        frames = traceback.extract_tb(current.__traceback__)[-12:]
        chain.append(
            {
                "type": f"{type(current).__module__}.{type(current).__qualname__}",
                "codes": codes,
                "stack": [f"{_module_path(frame.filename)}:{frame.lineno} in {frame.name}" for frame in frames],
            }
        )
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return chain


def _module_path(filename: str) -> str:
    """Path from the import root, without the home directory of whoever runs this."""
    for root in ("/site-packages/", "/src/"):
        if root in filename:
            return filename.rsplit(root, 1)[1]
    return filename.rsplit("/", 1)[-1]
