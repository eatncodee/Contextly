"""Logs are structured, carry ids across threads, and never contain user content."""

import ast
import io
import json
import logging
import re
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from contextly.agent.graph import build_agent
from contextly.agent.memory import ConversationMemory
from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.interfaces.api import create_app
from contextly.logs import FIELDS, bind, configure_logging, get_logger, log_context
from contextly.resilience import CircuitBreaker, TransientError
from support import finish

SRC = Path(__file__).resolve().parents[1] / "src" / "contextly"
EVENT = re.compile(r"[a-z_]+\.[a-z_]+")
CANARY = "zebrafinch"
LEVEL_METHODS = {"debug", "info", "warning", "error", "exception", "critical"}


@pytest.fixture
def logs():
    """Capture everything the configured handler writes, at DEBUG, then restore logging."""
    root, ours, uvicorn, pypdf = (logging.getLogger(name) for name in ("", "contextly", "uvicorn", "pypdf"))
    before = [(logger, logger.level) for logger in (root, ours, uvicorn, pypdf)]
    handlers = list(root.handlers)
    stream = io.StringIO()
    configure_logging("DEBUG", "json", stream)
    yield stream
    root.handlers[:] = handlers
    for logger, level in before:
        logger.setLevel(level)


def _events(stream: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def _problems(source: str) -> list[str]:
    """Ways around `logger.<level>("area.name", listed_field=...)`, the only allowed form."""
    found = []
    tree = ast.parse(source)
    called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    assigned = {
        id(node.value): node.targets[0].id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
    }
    banned = {"logging", "traceback", "warnings", "contextly.logs"}
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Import) and any(alias.name in banned for alias in node.names):
            found.append(f"{line}: log through contextly.logs.get_logger")
        if isinstance(node, ast.ImportFrom) and node.module in banned - {"contextly.logs"}:
            found.append(f"{line}: log through contextly.logs.get_logger")
        if isinstance(node, ast.ImportFrom) and any(alias.asname for alias in node.names) and node.module == "contextly.logs":
            found.append(f"{line}: import log helpers under their own name")
        if isinstance(node, ast.Name) and node.id == "logging":
            found.append(f"{line}: log through contextly.logs.get_logger")
        if isinstance(node, ast.Attribute) and node.attr in {"stderr", "__stderr__"}:
            found.append(f"{line}: do not write to stderr directly")
        is_event = False
        if isinstance(node, ast.Attribute) and node.attr in LEVEL_METHODS:
            is_event = isinstance(node.value, ast.Name) and node.value.id == "logger"
            is_parser = isinstance(node.value, ast.Name) and node.value.id == "parser" and node.attr == "error"
            if id(node) in called and not is_event and not is_parser:
                found.append(f"{line}: call log methods on the module's `logger`")
            if is_event and id(node) not in called:
                found.append(f"{line}: a logger method is aliased")
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "get_logger" and assigned.get(id(node)) != "logger":
            found.append(f"{line}: assign get_logger to `logger`")
        is_event = isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "logger"
        if not (is_event or (isinstance(func, ast.Name) and func.id in {"bind", "log_context"})):
            continue
        if is_event and not (
            len(node.args) == 1 and isinstance(node.args[0], ast.Constant) and EVENT.fullmatch(str(node.args[0].value))
        ):
            found.append(f"{line}: the event must be one literal 'area.name'")
        for keyword in node.keywords:
            if keyword.arg not in FIELDS:
                found.append(f"{line}: field {keyword.arg!r} is not in logs.FIELDS")
    return found


def test_every_log_call_in_the_project_uses_named_events_and_listed_fields():
    # The CLI prints benchmark progress to stderr for the person running it.
    allowed = {"interfaces/cli.py": "do not write to stderr directly"}
    problems = {}
    for path in SRC.rglob("*.py"):
        name = str(path.relative_to(SRC))
        found = [item for item in _problems(path.read_text(encoding="utf-8")) if not item.endswith(allowed.get(name, "-"))]
        if found and name != "logs.py":
            problems[name] = found
    assert problems == {}


@pytest.mark.parametrize(
    "line",
    [
        'logger.exception("agent tool call failed for %r", question)',  # the leak this check exists for
        'logger.info(f"ingest.{name}")',
        'logger.info("ingest.done", question=q)',
        'logger.info("ingest.done", **facts)',
        "emit = logger.info",
        "logger = logging.getLogger(__name__)",
        "bind(filename=name)",
        "log = get_logger(__name__)",
        "get_logger(__name__).info(question)",
        "self.logger.warning(question)",
        "from logging import getLogger",
        "import contextly.logs as logs",
        "from contextly.logs import bind as attach",
        "sys.stderr.write(question)",
        "import warnings",
    ],
)
def test_the_log_call_check_catches_each_kind_of_leak(line):
    assert _problems(line)


def test_user_content_never_reaches_the_logs(tmp_path, logs):
    key = f"{CANARY}-key-0123456789"
    keys = tmp_path / "keys.json"
    keys.write_text(json.dumps({key: {"tenant": "acme", "write": True}}), encoding="utf-8")
    rag = ProductionRAG(
        Settings(
            embedding_provider="local-hash", chroma_path=tmp_path / "chroma", vector_store="chroma", upload_dir=tmp_path / "uploads",
            chunker="section", generator="extractive", api_keys_file=keys, max_upload_bytes=5000,
        )
    )
    client = TestClient(create_app(rag=rag), raise_server_exceptions=False)
    auth = {"x-api-key": key}
    body = f"# Refunds\n\nThe {CANARY} refund window is 14 days.\n".encode()

    def upload(name: str, content: bytes, **extra):
        return client.post("/ingest", files={"file": (name, content)}, headers=auth, **extra)

    assert finish(client, upload(f"{CANARY}.md", body), auth)["status"] == "succeeded"
    assert finish(client, upload(f"{CANARY}.pdf", b"%PDF-1.4 " + CANARY.encode()), auth)["status"] == "failed"
    assert upload(f"{CANARY}.csv", body).status_code == 400
    assert upload(f"{CANARY}.md", body, data={"acl": CANARY}).status_code == 403
    assert upload(f"{CANARY}.md", CANARY.encode() * 1000).status_code == 413
    assert client.post("/query", json={"question": f"What is the {CANARY} refund window?"}, headers=auth).status_code == 200
    assert client.post("/query", json={"question": "q"}, headers={"x-api-key": CANARY}).status_code == 401
    assert client.get(f"/{CANARY}?q={CANARY}").status_code == 404
    client.get("/health", headers={"x-request-id": f"{CANARY} {CANARY}"})
    assert client.delete(f"/documents/{CANARY}.md", headers=auth).status_code == 200

    def explode(*args, **kwargs):
        raise RuntimeError(f"could not answer {CANARY}") from ValueError(CANARY)

    rag.retriever.retrieve = explode  # type: ignore[method-assign]
    failed = client.post("/query", json={"question": CANARY}, headers={**auth, "x-request-id": "trace-500"})
    assert (failed.status_code, failed.text, failed.headers["x-request-id"]) == (500, "Internal Server Error", "trace-500")
    build_agent(rag, ConversationMemory(tmp_path / "agent.db")).ask(f"What is {CANARY}?")

    names = {event["event"] for event in _events(logs)}
    assert {
        "app.ready", "job.queued", "job.succeeded", "job.failed", "ingest.finished", "query.finished", "source.deleted",
        "http.request", "http.failed", "agent.tool_failed", "agent.finished",
    } <= names
    assert CANARY not in logs.getvalue()


def test_one_request_id_links_the_request_ingest_and_query_lines(tmp_path, logs):
    client = TestClient(
        create_app(Settings(embedding_provider="local-hash", chroma_path=tmp_path / "chroma", vector_store="chroma", upload_dir=tmp_path / "uploads", generator="extractive"))
    )
    response = client.post("/ingest", files={"file": ("a.md", b"# A\n\nRefunds take 14 days.\n")}, headers={"x-request-id": "trace-1"})
    assert response.headers["x-request-id"] == "trace-1"
    finish(client, response)
    client.post("/query", json={"question": "How long do refunds take?"}, headers={"x-request-id": "trace-2"})
    client.post("/evaluate", json={"question": "How long do refunds take?"}, headers={"x-request-id": "trace-3"})
    by_id = {
        wanted: sorted(event["event"] for event in _events(logs) if event.get("request_id") == wanted)
        for wanted in ("trace-1", "trace-2", "trace-3")
    }
    assert by_id == {
        "trace-1": ["http.request", "ingest.finished", "job.queued", "job.succeeded"],
        "trace-2": ["http.request", "query.finished"],
        "trace-3": ["http.request", "query.finished"],
    }
    assert len({event["job_id"] for event in _events(logs) if "job_id" in event}) == 1
    request = next(event for event in _events(logs) if event["event"] == "http.request")
    assert (request["route"], request["status"], request["tenant"]) == ("/ingest", 202, "public")


@pytest.mark.parametrize("sent", ["has space", "x" * 65, "a\u00e9", ""])
def test_an_unsafe_request_id_is_replaced(tmp_path, sent):
    client = TestClient(create_app(Settings(embedding_provider="local-hash", chroma_path=tmp_path / "c", vector_store="chroma")))
    got = client.get("/health", headers={"x-request-id": sent.encode("latin-1")}).headers["x-request-id"]
    assert re.fullmatch(r"[0-9a-f]{32}", got)


def test_rejected_requests_say_why(tmp_path, logs):
    keys = tmp_path / "keys.json"
    keys.write_text(json.dumps({"reader-key-0123456789": {"tenant": "acme"}}), encoding="utf-8")
    client = TestClient(
        create_app(Settings(embedding_provider="local-hash", chroma_path=tmp_path / "c", vector_store="chroma", api_keys_file=keys, rate_limit_per_minute=2))
    )
    reader = {"x-api-key": "reader-key-0123456789"}
    client.get("/documents")
    client.delete("/documents/a.md", headers=reader)
    client.get("/documents", headers=reader)
    client.get("/documents", headers=reader)
    seen = [(event["status"], event.get("reason")) for event in _events(logs) if event["event"] == "http.request"]
    assert seen == [(401, "bad_api_key"), (403, "read_only_key"), (200, None), (429, "rate_limit")]


def test_context_reaches_copied_threads_and_ends_with_the_block(logs):
    import contextvars

    logger = get_logger("contextly.test")
    with log_context(request_id="r1"):
        worker = threading.Thread(target=contextvars.copy_context().run, args=(lambda: bind(tenant="acme"),))
        worker.start()
        worker.join()
        logger.info("test.inside")
    bind(tenant="ignored")
    logger.info("test.outside")
    inside, outside = _events(logs)
    assert (inside["request_id"], inside["tenant"]) == ("r1", "acme")
    assert "request_id" not in outside and "tenant" not in outside


def test_errors_keep_the_type_codes_and_location_but_not_the_message(logs):
    try:
        Path(f"/{CANARY}").read_text(encoding="utf-8")
    except OSError:
        get_logger("contextly.test").exception("test.failed")
    [event] = _events(logs)
    [error] = event["error"]
    assert error["type"] == "builtins.FileNotFoundError" and error["codes"] == {"errno": 2}
    assert error["stack"][0].startswith("test_logs.py:")
    assert not any("/home/" in frame for frame in error["stack"])
    assert CANARY not in logs.getvalue()


def test_a_value_cannot_forge_a_second_log_line(logs):
    stream = io.StringIO()
    configure_logging("INFO", "text", stream)
    get_logger("contextly.test").info("test.done", reason="x\n2026 ERROR fake.event")
    logging.getLogger("uvicorn.error").warning("first\nsecond")
    assert len(stream.getvalue().splitlines()) == 2


def test_breaker_changes_are_logged_once(logs):
    now = [0.0]
    breaker = CircuitBreaker(failure_threshold=2, reset_after=10, clock=lambda: now[0])

    def fail():
        raise TransientError("down")

    for _ in range(2):
        with pytest.raises(TransientError):
            breaker.call(fail)
    now[0] = 11
    breaker.call(lambda: None)
    assert [event["event"] for event in _events(logs)] == ["breaker.opened", "breaker.half_open", "breaker.closed"]


def test_unknown_level_or_format_is_an_error():
    with pytest.raises(ValueError, match="LOG_LEVEL"):
        configure_logging("LOUD")
    with pytest.raises(ValueError, match="LOG_FORMAT"):
        configure_logging("INFO", "xml")


def test_unlisted_fields_and_free_text_are_removed_at_runtime(logs):
    logger = get_logger("contextly.test")
    with log_context(tenant=f"{CANARY} text", question=CANARY):  # type: ignore[call-arg]
        logger.info("test.done", reason=f"no {CANARY}", doc_id=f"{CANARY}.pdf", answer=CANARY, chunks=3)
        logger.info(f"What is {CANARY}?")  # noqa: G004 - the mistake under test
    first, second = _events(logs)
    assert (first["tenant"], first["reason"], first["doc_id"], first["chunks"]) == (
        first["tenant"], "<redacted>", "<redacted>", 3,
    )
    assert first["tenant"].startswith("sha256:")
    assert second["event"] == "log.invalid_event"
    assert CANARY not in logs.getvalue()


def test_library_messages_are_withheld_but_located(logs):
    logging.getLogger("asyncio").error("Task failed: %s", CANARY)
    [event] = _events(logs)
    assert (event["logger"], event["event"]) == ("asyncio", "library.message")
    assert event["location"].startswith("test_logs.py:")
    assert CANARY not in logs.getvalue()


def test_a_real_server_logs_no_request_content(tmp_path):
    """TestClient never runs uvicorn, whose own loggers print raw paths."""
    import os
    import socket
    import subprocess
    import sys
    import time

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {
        **os.environ, "EMBEDDING_PROVIDER": "local-hash", "GEMINI_API_KEY": "", "DATABASE_URL": "", "LANGFUSE_PUBLIC_KEY": "",
        "LANGFUSE_SECRET_KEY": "", "CHROMA_PATH": str(tmp_path / "chroma"), "LOG_LEVEL": "DEBUG", "LOG_FORMAT": "json",
    }
    server = subprocess.Popen(
        [sys.executable, "-c", "from contextly import main; main()", "serve", "--port", str(port)],
        env=env, stderr=subprocess.PIPE, text=True,
    )

    def send(extra: str) -> bytes:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
            conn.sendall(f"GET /documents/{CANARY}.pdf?q={CANARY} HTTP/1.1\r\nHost: x\r\nConnection: {extra}\r\n\r\n".encode())
            return conn.recv(200)

    try:
        for _ in range(100):
            try:
                send("close")
                break
            except ConnectionRefusedError:
                time.sleep(0.1)
        upgrade = "Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ=="
        assert b" 40" in send(upgrade)
        with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
            conn.sendall(f"{CANARY} not http\r\n\r\n".encode())
            conn.recv(100)
    finally:
        server.terminate()
        _, err = server.communicate(timeout=15)
    assert "http.request" in err
    assert CANARY not in err


def test_a_malformed_database_url_does_not_print_its_password(tmp_path):
    from contextly.indexing.base import open_store
    from contextly.indexing.embeddings import HashEmbedder

    with pytest.raises(RuntimeError, match="DATABASE_URL") as caught:
        open_store(Settings(database_url=f"postgres//admin:{CANARY}@db/x", vector_store="pgvector"), HashEmbedder())
    import traceback

    assert CANARY not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("value", ["postgresql://admin:pw@db/x", "sk-live-abc123", "Q3-layoffs.pdf", "a b"])
def test_a_reason_cannot_hold_a_url_key_or_filename(logs, value):
    get_logger("contextly.test").info("test.done", reason=value, store=value.replace("Q3-layoffs.pdf", "x y"))
    assert _events(logs)[0]["reason"] == "<redacted>"


def test_a_damaged_pdf_cannot_flood_the_logs(tmp_path, logs):
    import io as bytes_io

    from pypdf import PdfWriter

    from contextly.ingestion.loaders import load_bytes

    writer = PdfWriter()
    for _ in range(50):
        writer.add_blank_page(100, 100)
    buffer = bytes_io.BytesIO()
    writer.write(buffer)
    # Shifting the first object makes every cross-reference offset wrong.
    head, rest = buffer.getvalue().split(b"\n", 1)
    load_bytes("a.pdf", head + b"\n%xx" + b"\n" + rest)
    assert _events(logs) == []
