"""Replacing a source is atomic and ordered, in both stores and across processes."""

import os
import signal
import subprocess
import sys
import textwrap
import threading
import uuid
from pathlib import Path

import pytest

from contextly.config import Settings
from contextly.domain import Chunk
from contextly.indexing.base import SourceForbidden, open_store
from contextly.indexing.embeddings import HashEmbedder

needs_postgres = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL is not set")


@pytest.fixture(params=["chroma", pytest.param("pgvector", marks=needs_postgres)])
def store(request, tmp_path):
    opened = open_store(_settings(request.param, tmp_path, f"ver_{uuid.uuid4().hex[:8]}"), HashEmbedder())
    yield opened
    opened.reset()


def _settings(kind: str, tmp_path: Path, collection: str) -> Settings:
    return Settings(
        embedding_provider="local-hash",
        vector_store=kind,
        database_url=os.environ.get("DATABASE_URL"),
        collection_name=collection,
        chroma_path=tmp_path / "chroma",
    )


def _chunks(text: str, count: int = 2, tenant: str = "acme", acl: str = "*") -> tuple[list[Chunk], list[list[float]]]:
    chunks = [
        Chunk(
            id=f"{tenant}:{text}:{index}",
            text=f"{text} {index}",
            body=text,
            metadata={"source": "a.md", "tenant_id": tenant, "acl": [acl], "chunk_index": index},
        )
        for index in range(count)
    ]
    return chunks, HashEmbedder().embed_documents([chunk.text for chunk in chunks])


def _texts(store) -> set[str]:
    return {chunk.text.rsplit(" ", 1)[0] for chunk in store.scan()}


def test_a_slow_older_upload_cannot_replace_a_newer_one(store):
    older, newer = store.next_version(), store.next_version()
    assert store.replace_source("a.md", "acme", *_chunks("new"), version=newer) == "indexed"
    assert store.replace_source("a.md", "acme", *_chunks("old"), version=older) == "superseded"
    assert _texts(store) == {"new"}


def test_an_upload_accepted_before_a_delete_does_not_bring_the_document_back(store):
    store.replace_source("a.md", "acme", *_chunks("first"), version=store.next_version())
    queued = store.next_version()
    assert store.delete_source("a.md", tenant="acme") == 2
    assert store.replace_source("a.md", "acme", *_chunks("queued"), version=queued) == "superseded"
    assert store.count() == 0
    assert store.replace_source("a.md", "acme", *_chunks("later"), version=store.next_version()) == "indexed"


def test_a_delete_across_all_tenants_supersedes_each_tenants_queued_upload(store):
    for tenant in ("acme", "globex"):
        store.replace_source("a.md", tenant, *_chunks("first", tenant=tenant), version=store.next_version())
    queued = store.next_version()
    assert store.delete_source("a.md") == 4
    for tenant in ("acme", "globex"):
        assert store.replace_source("a.md", tenant, *_chunks("q", tenant=tenant), version=queued) == "superseded"


def test_a_delete_that_removes_nothing_does_not_block_a_queued_upload(store):
    store.replace_source("a.md", "acme", *_chunks("hr", acl="hr"), version=store.next_version())
    queued = store.next_version()
    assert store.delete_source("a.md", tenant="acme", groups=("eng",)) == 0
    assert store.replace_source("a.md", "acme", *_chunks("queued"), version=queued) == "indexed"


def test_repeating_a_version_is_safe_and_shorter_documents_leave_no_leftovers(store):
    store.replace_source("a.md", "acme", *_chunks("long", count=5), version=store.next_version())
    version = store.next_version()
    for _ in range(2):
        assert store.replace_source("a.md", "acme", *_chunks("short", count=1), version=version) == "indexed"
    assert store.count() == 1
    assert store.replace_source("a.md", "acme", [], [], version=store.next_version()) == "indexed"
    assert store.count() == 0


def test_the_writer_must_be_able_to_read_what_it_replaces(store):
    store.replace_source("a.md", "acme", *_chunks("secret", acl="hr"), version=store.next_version())
    with pytest.raises(SourceForbidden):
        store.replace_source("a.md", "acme", *_chunks("fake"), version=store.next_version(), writer_groups=("eng",))
    assert _texts(store) == {"secret"}


def test_state_records_the_fingerprint_of_the_version_in_the_index(store):
    assert store.source_state("a.md", "acme") is None
    version = store.next_version()
    store.replace_source("a.md", "acme", *_chunks("x"), version=version, fingerprint="f1")
    state = store.source_state("a.md", "acme")
    assert state is not None and (state.version, state.fingerprint) == (version, "f1")
    store.delete_source("a.md", tenant="acme")
    state = store.source_state("a.md", "acme")
    assert state is not None and state.fingerprint == "" and state.version > version
    store.reset()
    assert store.source_state("a.md", "acme") is None


def _python(code: str, *args: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", textwrap.dedent(code), *args], stderr=subprocess.PIPE, text=True)


_OPEN = f"""
    import os, signal, sys
    sys.path.insert(0, {str(Path(__file__).parent)!r})
    from pathlib import Path
    from test_source_versions import _settings, _chunks
    from contextly.indexing.base import open_store
    from contextly.indexing.embeddings import HashEmbedder
    store = open_store(_settings("pgvector", Path("."), sys.argv[1]), HashEmbedder())
"""


@needs_postgres
def test_a_worker_killed_mid_replace_leaves_the_old_version_searchable(tmp_path):
    collection = f"kill_{uuid.uuid4().hex[:8]}"
    store = open_store(_settings("pgvector", tmp_path, collection), HashEmbedder())
    try:
        store.replace_source("a.md", "acme", *_chunks("old"), version=store.next_version())
        worker = _python(
            _OPEN
            + """
    insert = store._insert
    def die_after_first_row(cursor, chunks, embeddings):
        insert(cursor, chunks[:1], embeddings[:1])
        os.kill(os.getpid(), signal.SIGKILL)
    store._insert = die_after_first_row
    store.replace_source("a.md", "acme", *_chunks("new"), version=store.next_version())
    """,
            collection,
        )
        worker.communicate(timeout=30)
        assert worker.returncode == -signal.SIGKILL
        assert _texts(store) == {"old"} and store.count() == 2
        # The dead worker's lock is gone, so a retry goes through.
        assert store.replace_source("a.md", "acme", *_chunks("new"), version=store.next_version()) == "indexed"
        assert _texts(store) == {"new"}
    finally:
        store.reset()


@needs_postgres
def test_processes_writing_one_source_leave_only_the_highest_version(tmp_path):
    collection = f"race_{uuid.uuid4().hex[:8]}"
    store = open_store(_settings("pgvector", tmp_path, collection), HashEmbedder())
    try:
        workers = [
            _python(
                _OPEN
                + """
    for turn in range(15):
        version = store.next_version()
        store.replace_source("a.md", "acme", *_chunks(f"v{version}", count=3), version=version)
    """,
                collection,
            )
            for _ in range(4)
        ]
        for worker in workers:
            _, err = worker.communicate(timeout=60)
            assert worker.returncode == 0, err
        state = store.source_state("a.md", "acme")
        assert state is not None
        assert _texts(store) == {f"v{state.version}"} and store.count() == 3
        assert state.version == store.next_version() - 1
    finally:
        store.reset()


@needs_postgres
def test_processes_can_open_a_new_collection_at_the_same_time(tmp_path):
    collections = [f"open_{uuid.uuid4().hex[:8]}" for _ in range(5)]
    barrier = threading.Barrier(6)
    errors: list[Exception] = []

    def open_all():
        try:
            for collection in collections:
                barrier.wait(timeout=30)
                open_store(_settings("pgvector", tmp_path, collection), HashEmbedder())
        except Exception as exc:  # noqa: BLE001 - reported by the assertion below
            errors.append(exc)
            barrier.abort()

    threads = [threading.Thread(target=open_all) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    for collection in collections:
        open_store(_settings("pgvector", tmp_path, collection), HashEmbedder()).reset()
    assert errors == []
