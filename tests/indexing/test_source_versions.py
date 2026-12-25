"""Replacing a source is atomic and ordered, in both stores and across processes."""

import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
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


def test_an_upload_accepted_while_a_delete_waits_is_kept(store):
    store.replace_source("a.md", "acme", *_chunks("first"), version=store.next_version())
    deleter, uploader = (open_store(store.settings, HashEmbedder()) for _ in range(2))
    writing, finish = threading.Event(), threading.Event()
    write_name = "upsert" if store.settings.vector_store == "chroma" else "_insert"
    write = getattr(store, write_name)

    def slow_write(*args):
        writing.set()
        assert finish.wait(timeout=30)
        write(*args)

    setattr(store, write_name, slow_write)
    with ThreadPoolExecutor() as pool:
        try:
            replacing = pool.submit(store.replace_source, "a.md", "acme", *_chunks("slow"), version=store.next_version())
            assert writing.wait(timeout=30)
            deleting = pool.submit(deleter.delete_source, "a.md", tenant="acme")
            time.sleep(0.3)
            version = pool.submit(uploader.next_version).result(timeout=10)
            assert not deleting.done()
            # The store whose delete is waiting still answers searches.
            assert pool.submit(deleter.search, "first").result(timeout=10)
        finally:
            finish.set()
        assert (replacing.result(timeout=30), deleting.result(timeout=30)) == ("indexed", 2)
        assert uploader.replace_source("a.md", "acme", *_chunks("newest"), version=version) == "indexed"
    assert _texts(store) == {"newest"}


def test_a_delete_leaves_a_document_uploaded_after_it_was_requested(store, monkeypatch):
    store.replace_source("a.md", "acme", *_chunks("first"), version=store.next_version())
    requested = store.next_version()
    store.replace_source("a.md", "acme", *_chunks("newer"), version=store.next_version())
    monkeypatch.setattr(store, "next_version", lambda: requested)
    assert store.delete_source("a.md", tenant="acme") == store.delete_source("a.md") == 0
    assert _texts(store) == {"newer"}


def test_order_holds_between_two_stores_opened_on_one_collection(store):
    other = open_store(store.settings, HashEmbedder())
    older, newer = store.next_version(), other.next_version()
    assert older < newer
    other.replace_source("a.md", "acme", *_chunks("new"), version=newer)
    assert store.replace_source("a.md", "acme", *_chunks("old"), version=older) == "superseded"
    queued = store.next_version()
    other.delete_source("a.md", tenant="acme")
    assert store.replace_source("a.md", "acme", *_chunks("queued"), version=queued) == "superseded"


def test_a_delete_across_all_tenants_includes_chunks_from_before_tenants(store):
    chunks, embeddings = _chunks("legacy")
    for chunk in chunks:
        del chunk.metadata["tenant_id"]
    store.upsert(chunks, embeddings)
    assert store.delete_source("a.md", tenant="acme") == 0
    assert store.delete_source("a.md") == 2


def test_a_failed_write_is_not_later_taken_for_unchanged(store, monkeypatch):
    first = store.next_version()
    store.replace_source("a.md", "acme", *_chunks("first"), version=first, fingerprint="f1")
    with monkeypatch.context() as patched:
        patched.setattr(store, "_bump", lambda *_: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            store.replace_source("a.md", "acme", *_chunks("second"), version=store.next_version(), fingerprint="f2")
    unchanged = store.confirm_source("a.md", "acme", store.next_version(), "f1")
    assert not unchanged or _texts(store) == {"first"}


def test_a_document_larger_than_one_chroma_write_is_stored_whole(store):
    limit = store.client.get_max_batch_size() if store.settings.vector_store == "chroma" else 5461
    chunks, embeddings = _chunks("big", count=limit + 1)
    assert store.replace_source("a.md", "acme", chunks, embeddings, version=store.next_version()) == "indexed"
    assert {chunk.id for chunk in store.scan()} == {chunk.id for chunk in chunks}


def test_no_operation_exceeds_what_chroma_takes_at_once(tmp_path, monkeypatch):
    """Chroma fails above 5,461 chunks in a write and above 32,766 in a read with metadata."""
    store = open_store(_settings("chroma", tmp_path, "limits"), HashEmbedder())
    monkeypatch.setattr(store.client, "get_max_batch_size", lambda: 2)
    collection = type(store.collection)
    get, upsert = collection.get, collection.upsert

    def limited_get(self, *args, **options):
        rows = get(self, *args, **options)
        assert options["include"] == [] or len(rows["ids"]) <= 2
        return rows

    def limited_upsert(self, **batch):
        assert len(batch["ids"]) <= 2
        upsert(self, **batch)

    monkeypatch.setattr(collection, "get", limited_get)
    monkeypatch.setattr(collection, "upsert", limited_upsert)
    chunks, embeddings = _chunks("x", count=5)
    for _ in range(2):
        store.replace_source("a.md", "acme", chunks, embeddings, version=store.next_version(), writer_groups=("eng",))
    assert [(chunk.id, chunk.text) for chunk in store.scan()] == [(chunk.id, chunk.text) for chunk in chunks]
    assert [(row["source"], row["chunks"]) for row in store.list_sources(tenant="acme")] == [("a.md", 5)]
    assert store.delete_source("a.md", tenant="acme") == 5


def test_a_write_that_fails_part_way_leaves_only_the_old_document(tmp_path, monkeypatch):
    store = open_store(_settings("chroma", tmp_path, "partial"), HashEmbedder())
    old, old_embeddings = _chunks("old", count=3)
    new, new_embeddings = _chunks("new", count=5)
    shared, shared_embedding = old[0], old_embeddings[0]
    store.replace_source("a.md", "acme", old, old_embeddings, version=store.next_version(), fingerprint="f1")
    monkeypatch.setattr(store.client, "get_max_batch_size", lambda: 2)
    collection = type(store.collection)
    write, calls, seen = collection.upsert, [], []

    def fail_on_the_third(self, **batch):
        calls.append(batch["ids"])
        if len(calls) == 3:
            seen.append((store.revision(), store.count()))
            raise OSError("disk full")
        write(self, **batch)

    monkeypatch.setattr(collection, "upsert", fail_on_the_third)
    with pytest.raises(OSError, match="disk full"):
        store.replace_source(
            "a.md", "acme", [shared, *new], [shared_embedding, *new_embeddings], version=store.next_version(), fingerprint="f2"
        )
    assert [len(ids) for ids in calls] == [2, 2, 2]
    (revision, count), = seen
    assert count == 6, "the test must fail after part of the new document was written"
    assert {chunk.id for chunk in store.scan()} == {chunk.id for chunk in old}
    assert store.revision() > revision, "a search index cached during the write must be rebuilt"
    assert not store.confirm_source("a.md", "acme", store.next_version(), "f1")


def test_a_delete_without_a_name_deletes_nothing(store):
    store.replace_source("a.md", "acme", *_chunks("kept"), version=store.next_version())
    assert store.delete_source("", tenant="acme") == store.delete_source("") == 0
    assert _texts(store) == {"kept"}


@needs_postgres
def test_a_store_opens_on_an_empty_database(tmp_path):
    """Other tests share a database that already has the extension, which hid a failure here."""
    import psycopg

    url, name = os.environ["DATABASE_URL"], f"empty_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            settings = replace(_settings("pgvector", tmp_path, "first"), database_url=url.rsplit("/", 1)[0] + f"/{name}")
            store = open_store(settings, HashEmbedder())
            assert store.replace_source("a.md", "acme", *_chunks("x"), version=store.next_version()) == "indexed"
            assert store.count() == 2
        finally:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@needs_postgres
def test_a_reset_killed_half_way_leaves_a_working_collection(tmp_path):
    collection = f"reset_{uuid.uuid4().hex[:8]}"
    store = open_store(_settings("pgvector", tmp_path, collection), HashEmbedder())
    try:
        store.replace_source("a.md", "acme", *_chunks("old"), version=store.next_version())
        worker = _python(_OPEN + """
    store._bump = lambda cursor: os.kill(os.getpid(), signal.SIGKILL)
    store.reset()
    """, collection)
        worker.communicate(timeout=30)
        assert worker.returncode == -signal.SIGKILL
        assert _texts(store) == {"old"}
    finally:
        store.reset()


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
