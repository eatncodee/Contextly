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

SRC = Path(__file__).resolve().parents[1] / "src" / "contextly"
EVENT = re.compile(r"[a-z_]+\.[a-z_]+")
CANARY = "zebrafinch"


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
    """Log calls that could carry content: free text, unlisted fields, or a bypassed wrapper."""
    found = []
    tree = ast.parse(source)
    called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id == "logging" and node.attr == "getLogger":
                found.append(f"{node.lineno}: use contextly.logs.get_logger")
            if node.value.id == "logger" and id(node) not in called:
                found.append(f"{node.lineno}: a logger method is aliased")
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        is_event = isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "logger"
        is_context = isinstance(func, ast.Name) and func.id in {"bind", "log_context"}
        if not (is_event or is_context):
            continue
        args = node.args[1:] if is_event and isinstance(func, ast.Attribute) and func.attr == "log" else node.args
        if is_event and not (
            len(args) == 1 and isinstance(args[0], ast.Constant) and EVENT.fullmatch(str(args[0].value))
        ):
            found.append(f"{node.lineno}: the event must be one literal 'area.name'")
        for keyword in node.keywords:
            if keyword.arg not in FIELDS:
                found.append(f"{node.lineno}: field {keyword.arg!r} is not in logs.FIELDS")
    return found


def test_every_log_call_in_the_project_uses_named_events_and_listed_fields():
    problems = {
        str(path.relative_to(SRC)): found
        for path in SRC.rglob("*.py")
        if path.name != "logs.py" and (found := _problems(path.read_text(encoding="utf-8")))
    }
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
            embedding_provider="local-hash", chroma_path=tmp_path / "chroma", vector_store="chroma",
            chunker="section", generator="extractive", api_keys_file=keys, max_upload_bytes=5000,
        )
    )
    client = TestClient(create_app(rag=rag), raise_server_exceptions=False)
    auth = {"x-api-key": key}
    body = f"# Refunds\n\nThe {CANARY} refund window is 14 days.\n".encode()

    def upload(name: str, content: bytes, **extra):
        return client.post("/ingest", files={"file": (name, content)}, headers=auth, **extra)

    assert upload(f"{CANARY}.md", body).status_code == 200
    assert upload(f"{CANARY}.pdf", b"%PDF-1.4 " + CANARY.encode()).status_code == 200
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
    assert client.post("/query", json={"question": CANARY}, headers=auth).status_code == 500
    build_agent(rag, ConversationMemory(tmp_path / "agent.db")).ask(f"What is {CANARY}?")

    names = {event["event"] for event in _events(logs)}
    assert {
        "app.ready", "ingest.finished", "ingest.failed", "query.finished", "source.deleted",
        "http.request", "http.failed", "agent.tool_failed", "agent.finished",
    } <= names
    assert CANARY not in logs.getvalue()


def test_one_request_id_links_the_request_ingest_and_query_lines(tmp_path, logs):
    client = TestClient(
        create_app(Settings(embedding_provider="local-hash", chroma_path=tmp_path / "chroma", vector_store="chroma", generator="extractive"))
    )
    response = client.post("/ingest", files={"file": ("a.md", b"# A\n\nRefunds take 14 days.\n")}, headers={"x-request-id": "trace-1"})
    assert response.headers["x-request-id"] == "trace-1"
    client.post("/query", json={"question": "How long do refunds take?"}, headers={"x-request-id": "trace-2"})
    by_id = {
        wanted: [event["event"] for event in _events(logs) if event.get("request_id") == wanted]
        for wanted in ("trace-1", "trace-2")
    }
    assert by_id == {"trace-1": ["ingest.finished", "http.request"], "trace-2": ["query.finished", "http.request"]}
    request = next(event for event in _events(logs) if event["event"] == "http.request")
    assert (request["route"], request["status"], request["tenant"]) == ("/ingest", 200, "public")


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
    logging.getLogger("library").warning("first\nsecond")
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
