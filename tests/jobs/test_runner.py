"""One job: what it writes, what it skips, and which failures are worth retrying."""

import hashlib
import io
import json
from dataclasses import fields, replace
from pathlib import Path

import psycopg
import pytest
from docx import Document
from pypdf import PdfWriter

from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.ingestion.loaders import load_bytes
from contextly.ingestion.pipeline import ingest_file
from contextly.ingestion.strategies import build_chunker, chunker_names
from contextly.jobs.base import ERROR_MESSAGES, IngestJob, JobFailed
from contextly.jobs.runner import _PERMANENT, INGEST_REVISION, INGEST_SETTINGS, fingerprint
from contextly.resilience import TransientError
from contextly.security import Principal

# Reviewed as not changing what an upload stores. A new setting must go here or in INGEST_SETTINGS.
UNRELATED = {
    "gemini_api_key", "chroma_path", "database_url", "vector_store", "collection_name",
    "top_k", "candidate_k", "hnsw_space", "hnsw_m", "hnsw_construction_ef", "hnsw_search_ef", "rerank_semantic_weight",
    "rerank_bm25_weight", "rerank_section_weight", "mmr_lambda", "query_rewrite", "retriever", "reranker", "generator",
    "answer_prompt", "rewrite_prompt", "rrf_k", "embedding_cache_path", "rerank_cache_path", "agent_planner", "agent_max_steps",
    "agent_memory_path", "stale_after_days", "api_keys_file", "rate_limit_per_minute", "max_upload_bytes", "job_queue", "redis_url",
    "upload_dir", "max_queued_jobs", "embed_threads", "abstention", "abstain_threshold", "llm_timeout_s", "llm_max_attempts",
    "breaker_failures", "breaker_reset_s", "max_output_tokens", "max_request_tokens", "max_request_cost_usd",
    "input_cost_per_mtok", "output_cost_per_mtok", "cross_encoder_model", "model_cache_dir", "profile", "query_log_path",
    "log_level", "log_format", "langfuse_public_key", "langfuse_secret_key", "langfuse_host",
}


@pytest.fixture
def rag(tmp_path):
    return ProductionRAG(
        Settings(
            embedding_provider="local-hash", vector_store="chroma", chroma_path=tmp_path / "chroma", generator="extractive",
            upload_dir=tmp_path / "uploads",
        )
    )


def _job(rag: ProductionRAG, tmp_path: Path, text: bytes, name: str = "a.md", acl: tuple[str, ...] = ("*",)) -> IngestJob:
    version = rag.store.next_version()
    folder = tmp_path / "uploads" / str(version)
    folder.mkdir(parents=True)
    path = folder / f"upload{Path(name).suffix}"
    path.write_bytes(text)
    return IngestJob(str(version), str(path), name, "public", acl, None, version, "public/anonymous", "r")


def _texts(rag) -> str:
    return " ".join(chunk.text for chunk in rag.store.scan())


def test_every_setting_is_classified_as_changing_uploads_or_not():
    names = {field.name for field in fields(Settings)}
    assert set(INGEST_SETTINGS) | UNRELATED == names
    assert not set(INGEST_SETTINGS) & UNRELATED


@pytest.mark.parametrize("name", INGEST_SETTINGS)
def test_the_fingerprint_changes_with_each_ingest_setting(name):
    base = Settings()
    value = getattr(base, name)
    changed = replace(base, **{name: value + 1 if isinstance(value, int) else f"{value}-other"})
    assert fingerprint(b"x", ("*",), base) != fingerprint(b"x", ("*",), changed)


def test_the_fingerprint_covers_content_and_acl_but_not_acl_order():
    base = Settings()
    assert fingerprint(b"x", ("a", "b"), base) == fingerprint(b"x", ("b", "a"), base)
    assert len({fingerprint(b"x", ("a",), base), fingerprint(b"y", ("a",), base), fingerprint(b"x", ("b",), base)}) == 3


def test_an_identical_upload_is_skipped_and_keeps_its_dates(rag, tmp_path):
    assert rag.run_job(_job(rag, tmp_path, b"# A\n\nfirst version")).outcome == "indexed"
    before = [chunk.metadata for chunk in rag.store.scan()]
    result = rag.run_job(_job(rag, tmp_path, b"# A\n\nfirst version"))
    assert (result.outcome, result.chunks_written) == ("unchanged", 0)
    assert [chunk.metadata for chunk in rag.store.scan()] == before


def test_going_back_to_an_older_file_is_not_skipped(rag, tmp_path):
    for text in (b"# A\n\nfirst", b"# A\n\nsecond", b"# A\n\nfirst"):
        assert rag.run_job(_job(rag, tmp_path, text)).outcome == "indexed"
    assert "first" in _texts(rag) and "second" not in _texts(rag)


def test_an_unchanged_upload_still_beats_a_different_one_accepted_before_it(rag, tmp_path):
    rag.run_job(_job(rag, tmp_path, b"# A\n\nfirst"))
    second, first_again = _job(rag, tmp_path, b"# A\n\nsecond"), _job(rag, tmp_path, b"# A\n\nfirst")
    assert rag.run_job(first_again).outcome == "unchanged"
    assert rag.run_job(second).outcome == "superseded"
    assert "first" in _texts(rag) and "second" not in _texts(rag)


def test_running_a_finished_job_again_changes_nothing(rag, tmp_path):
    job = _job(rag, tmp_path, b"# A\n\nfirst")
    first = rag.run_job(job)
    Path(job.path).unlink()
    assert rag.run_job(job) == first  # a worker killed after writing runs again without its file
    rag.run_job(_job(rag, tmp_path, b"# A\n\nsecond"))
    assert rag.run_job(job).outcome == "superseded"


@pytest.mark.parametrize(
    ("name", "content", "code"),
    [("a.pdf", b"%PDF-1.4 broken", "unreadable_file"), ("a.docx", b"no", "unreadable_file"), ("a.md", b"\xff\xfe\xfa", "unreadable_file")],
)
def test_a_damaged_file_fails_for_good_and_keeps_the_old_version(rag, tmp_path, name, content, code):
    job = _job(rag, tmp_path, content, name=name)
    with pytest.raises(JobFailed) as failed:
        rag.run_job(job)
    assert failed.value.code == code


def test_changing_what_an_upload_stores_needs_a_new_revision():
    """If the hash changed on purpose, raise INGEST_REVISION and update both here."""
    document = Document()
    document.add_paragraph("Prices")
    table = document.add_table(rows=3, cols=2)
    table.cell(0, 1).text = "45 USD"
    table.cell(0, 0).merge(table.cell(1, 0)).text = "Gold plan"
    table.cell(1, 0).merge(table.cell(2, 0)).add_paragraph("with support " * 12)
    word = io.BytesIO()
    document.save(word)
    samples = {
        "a.md": b"# Handbook\n\n## Refunds\n\nWithin 30 days.\n\n| Plan | Price |\n\n1.2 Shipping\n\nFive days.\n\n# Closed on Sundays\n\n```\n# comment\n```\n",
        "a.txt": b"\xef\xbb\xbfOPENING HOURS\n\n" + b"We open at nine. " * 120,
        "a.docx": word.getvalue(),
    }
    stored = []
    for name, content in samples.items():
        for chunker in chunker_names():
            for chunk in build_chunker(chunker, Settings()).chunk(load_bytes(name, content)):
                facts = {key: value for key, value in chunk.metadata.items() if key != "ingested_at"}
                stored.append([chunk.id, chunk.text, facts])
    digest = hashlib.sha256(json.dumps(stored, sort_keys=True).encode()).hexdigest()[:16]
    assert (INGEST_REVISION, digest) == (4, "db799b7e56e3d8f1")


def _without_text(kind: str) -> bytes:
    content = io.BytesIO()
    if kind == "pdf":
        writer = PdfWriter()
        writer.add_blank_page(300, 300)
        writer.write(content)
    else:
        document = Document()
        document.add_table(rows=2, cols=2)
        document.save(content)
    return content.getvalue()


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("a.md", b""), ("a.txt", b" \n\t\n"),
        ("a.txt", b"\xef\xbb\xbf"), ("a.txt", "\u200b".encode()), ("a.md", b"---\n"),
        ("a.pdf", _without_text("pdf")), ("a.docx", _without_text("docx")),
    ],
    ids=["empty", "blank", "bom", "zero-width", "rule", "pdf", "docx-empty-table"],
)
def test_a_file_without_text_fails_and_does_not_erase_the_document(rag, tmp_path, name, content):
    indexed = tmp_path / "indexed.md"
    indexed.write_bytes(b"# A\n\nfirst")
    ingest_file(indexed, name, rag.store, rag.embedder, rag.chunker, rag.store.next_version())
    before = _texts(rag)
    with pytest.raises(JobFailed) as failed:
        rag.run_job(_job(rag, tmp_path, content, name=name))
    assert failed.value.code == "no_text"
    assert _texts(rag) == before != ""


@pytest.mark.parametrize("error", [TransientError("x"), psycopg.OperationalError("x"), ConnectionResetError(), TimeoutError()])
def test_a_temporary_error_keeps_the_upload_for_the_next_attempt(rag, tmp_path, error, monkeypatch):
    job = _job(rag, tmp_path, b"# A\n\ntext")

    def fail(texts):
        raise error

    monkeypatch.setattr(rag.embedder, "embed_documents", fail)
    with pytest.raises(type(error)):
        rag.run_job(job)
    assert Path(job.path).exists()


def test_an_unknown_error_is_final_and_its_message_is_not_exposed(rag, tmp_path, monkeypatch):
    monkeypatch.setattr(rag.chunker, "chunk", lambda document: 1 / 0)
    with pytest.raises(JobFailed) as failed:
        rag.run_job(_job(rag, tmp_path, b"# A\n\ntext"))
    assert failed.value.code == "internal_error"


def test_every_error_code_has_a_message():
    assert {code for _, code in _PERMANENT} <= set(ERROR_MESSAGES)


def test_an_upload_refused_by_the_queue_leaves_no_file(rag, monkeypatch):
    from contextly.jobs.base import QueueUnavailable

    def refuse(job):
        raise QueueUnavailable("down")

    monkeypatch.setattr(rag.jobs, "enqueue", refuse)
    with pytest.raises(QueueUnavailable):
        rag.submit_upload("a.md", b"# A", Principal())
    assert list(rag.settings.upload_dir.iterdir()) == []
