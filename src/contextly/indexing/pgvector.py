"""Postgres collection backed by a pgvector HNSW index.

The connection string is `DATABASE_URL`. Opening this store connects, creates
the `vector` extension, and creates the collection table. Filters are SQL
predicates on the metadata JSON, applied in the same statement as the
nearest-neighbor probe.
"""

from __future__ import annotations

import json
import threading
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
from pgvector import Vector
from pgvector.psycopg import register_vector
from psycopg import sql
from psycopg.types.json import Json

from contextly.config import Settings
from contextly.domain import Chunk, RetrievedChunk
from contextly.indexing.base import IndexMismatch, SourceForbidden, SourceState, WriteOutcome
from contextly.indexing.embeddings import Embedder
from contextly.indexing.filters import MetadataFilter
from contextly.resilience import TransientError

_OPEN: weakref.WeakSet[PgVectorStore] = weakref.WeakSet()
_DROP_WAIT = "10s"


def _dial(dsn: str) -> psycopg.Connection:
    try:
        return psycopg.connect(dsn, connect_timeout=10, autocommit=True)
    except psycopg.Error as exc:
        kind = TransientError if isinstance(exc, psycopg.OperationalError) else RuntimeError
        raise kind(
            "Could not open the pgvector database. "
            "Check DATABASE_URL and that Postgres is reachable."
        ) from None  # psycopg quotes a malformed URL, password included


def drop_table(dsn: str, collection: str) -> None:
    """Remove a collection and every record of it. `reset` keeps it, empty and with its revision."""
    table = _table_name(collection)
    # An interrupted write can leave its connection inside a transaction, and the
    # drop would then wait for this same process forever.
    for store in list(_OPEN):
        if (store._dsn, store._table) == (dsn, table):
            store.close()
    with _dial(dsn) as conn, conn.transaction():
        conn.execute(sql.SQL("SET LOCAL lock_timeout = {}").format(_DROP_WAIT))
        conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(table)))
        for records, column in (("contextly_collections", "name"), ("contextly_revisions", "name"), ("contextly_sources", "collection")):
            if _table_exists(conn, records):
                conn.execute(
                    sql.SQL("DELETE FROM {} WHERE {} = %s").format(sql.Identifier(records), sql.Identifier(column)), (table,)
                )


class PgVectorStore:
    def __init__(self, settings: Settings, embedder: Embedder) -> None:
        if not settings.database_url:
            raise ValueError(
                "DATABASE_URL is required for the pgvector store. "
                "Leave VECTOR_STORE=auto until the connection string is set."
            )
        if settings.hnsw_space != "cosine":
            raise ValueError("The pgvector store uses cosine distance.")
        self.settings = settings
        self.embedder = embedder
        self._dsn: str = settings.database_url
        self._table = _table_name(settings.collection_name)
        self._lock = threading.RLock()
        # Writes have their own connection. Waiting there for another process
        # to finish with a source must not hold up searches or `next_version`.
        self._write_lock = threading.RLock()
        self._iterative_scan = False
        self._connect()
        _OPEN.add(self)
        self._open_collection()

    def _connect(self) -> None:
        self._conn = _dial(self._dsn)
        self._write_conn = _dial(self._dsn)

    def close(self) -> None:
        self._conn.close()
        self._write_conn.close()

    @contextmanager
    def _reading(self) -> Iterator[psycopg.Connection]:
        with self._lock:
            self._conn = self._live(self._conn)
            yield self._conn

    @contextmanager
    def _writing(self) -> Iterator[psycopg.Cursor]:
        """One transaction on the write connection."""
        with self._write_lock:
            self._write_conn = self._live(self._write_conn)
            with self._write_conn.transaction(), self._write_conn.cursor() as cursor:
                yield cursor

    def _live(self, conn: psycopg.Connection) -> psycopg.Connection:
        """`conn`, or a new connection when Postgres has closed it, for example by restarting."""
        try:
            # Reads what the server already sent, a goodbye included, without a round trip.
            conn.pgconn.consume_input()
            conn.pgconn.consume_input()
        except psycopg.OperationalError:
            conn.close()
        if conn.closed:
            conn = _dial(self._dsn)
            register_vector(conn)
        return conn

    def _open_collection(self) -> None:
        # `IF NOT EXISTS` is not safe against another process creating the same
        # object, and the API and its workers start together on an empty database.
        with self._lock, self._conn.transaction():
            self._conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('contextly:open', 0))")
            self._open_collection_locked()
        # After the commit: until then only `_conn` can see a newly created extension.
        register_vector(self._write_conn)

    def _open_collection_locked(self) -> None:
        try:
            self._conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        except Exception as exc:
            raise RuntimeError(
                "Postgres refused CREATE EXTENSION vector. "
                "Install pgvector and allow the extension on this database."
            ) from exc
        register_vector(self._conn)
        row = self._conn.execute(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        ).fetchone()
        self._iterative_scan = _version(row[0] if row else "0") >= (0, 8)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS contextly_revisions (
                name TEXT PRIMARY KEY,
                revision BIGINT NOT NULL
            )
            """
        )
        self._conn.execute("CREATE SEQUENCE IF NOT EXISTS contextly_source_versions")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS contextly_sources (
                collection TEXT NOT NULL,
                tenant TEXT NOT NULL,
                source TEXT NOT NULL,
                version BIGINT NOT NULL,
                fingerprint TEXT NOT NULL,
                PRIMARY KEY (collection, tenant, source)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS contextly_collections (
                name TEXT PRIMARY KEY,
                embedding_provider TEXT NOT NULL,
                embedding_dim INTEGER NOT NULL,
                ann_space TEXT NOT NULL,
                ann_m INTEGER NOT NULL,
                ann_construction_ef INTEGER NOT NULL,
                ann_search_ef INTEGER NOT NULL
            )
            """
        )
        row = self._conn.execute(
            """
            SELECT embedding_provider, embedding_dim, ann_space, ann_m,
                   ann_construction_ef, ann_search_ef
            FROM contextly_collections
            WHERE name = %s
            """,
            (self._table,),
        ).fetchone()
        if row is None:
            if _table_exists(self._conn, self._table):
                raise IndexMismatch(
                    f"Collection '{self.settings.collection_name}' has a table "
                    "without index metadata. Reset it before ingesting."
                )
            dim = int(self.embedder.dim)
            m = int(self.settings.hnsw_m)
            construction_ef = int(self.settings.hnsw_construction_ef)
            self._conn.execute(
                sql.SQL(
                    f"""
                    CREATE TABLE {{}} (
                        id TEXT PRIMARY KEY,
                        document TEXT NOT NULL,
                        embedding vector({dim}) NOT NULL,
                        metadata JSONB NOT NULL
                    )
                    """
                ).format(sql.Identifier(self._table))
            )
            self._conn.execute(
                sql.SQL(
                    f"""
                    CREATE INDEX {{}} ON {{}}
                    USING hnsw (embedding vector_cosine_ops)
                    WITH (m = {m}, ef_construction = {construction_ef})
                    """
                ).format(
                    sql.Identifier(_index_name(self._table)),
                    sql.Identifier(self._table),
                )
            )
            self._conn.execute(
                """
                INSERT INTO contextly_collections (
                    name, embedding_provider, embedding_dim, ann_space,
                    ann_m, ann_construction_ef, ann_search_ef
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    self._table,
                    self.embedder.name,
                    self.embedder.dim,
                    self.settings.hnsw_space,
                    self.settings.hnsw_m,
                    self.settings.hnsw_construction_ef,
                    self.settings.hnsw_search_ef,
                ),
            )
            return
        provider, width = row[0], row[1]
        if provider != self.embedder.name:
            raise IndexMismatch(
                f"Collection '{self.settings.collection_name}' was built with "
                f"embedder '{provider}', not '{self.embedder.name}'. "
                "Use a new collection or re-ingest."
            )
        if int(width) != self.embedder.dim:
            raise IndexMismatch(
                f"Collection '{self.settings.collection_name}' has embedding "
                f"dim {width}, not {self.embedder.dim}."
            )

    def index_metadata(self) -> dict:
        with self._reading() as conn:
            row = conn.execute(
                """
                SELECT embedding_provider, embedding_dim, ann_space, ann_m,
                       ann_construction_ef, ann_search_ef
                FROM contextly_collections
                WHERE name = %s
                """,
                (self._table,),
            ).fetchone()
        if row is None:
            return {}
        provider, width, space, m, construction_ef, search_ef = row
        return {
            "hnsw:space": space,
            "hnsw:M": int(m),
            "hnsw:construction_ef": int(construction_ef),
            "hnsw:search_ef": int(search_ef),
            "ann_space": space,
            "ann_m": int(m),
            "ann_construction_ef": int(construction_ef),
            "ann_search_ef": int(search_ef),
            "embedding_provider": provider,
            "embedding_dim": int(width),
            "vector_store": "pgvector",
        }

    def count(self) -> int:
        with self._reading() as conn:
            row = conn.execute(
                sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(self._table))
            ).fetchone()
        return int(row[0] if row else 0)

    def list_sources(
        self, tenant: str | None = None, groups: tuple[str, ...] | None = None
    ) -> list[dict[str, str | int]]:
        if self.count() == 0:
            return []
        where_sql, where_params = MetadataFilter(tenant=tenant, groups=groups).to_sql()
        with self._reading() as conn:
            rows = conn.execute(
                sql.SQL(
                    """
                    SELECT metadata->>'source' AS source,
                           (ARRAY_AGG(metadata->>'file_type'
                                ORDER BY metadata->>'ingested_at' DESC))[1] AS file_type,
                           COUNT(*)::int AS chunks,
                           MAX(metadata->>'ingested_at') AS ingested_at
                    FROM {}
                    {}
                    GROUP BY metadata->>'source'
                    ORDER BY metadata->>'source'
                    """
                ).format(
                    sql.Identifier(self._table),
                    sql.SQL("WHERE " + where_sql) if where_sql else sql.SQL(""),
                ),
                where_params,
            ).fetchall()
        listed: list[dict[str, str | int]] = []
        for source, file_type, chunks, ingested_at in rows:
            listed.append(
                {
                    "source": str(source or "unknown"),
                    "file_type": str(file_type or ""),
                    "chunks": int(chunks),
                    "ingested_at": str(ingested_at or ""),
                }
            )
        return listed

    def upsert(self, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
        if not chunks:
            return
        with self._writing() as cursor:
            self._insert(cursor, chunks, embeddings)
            self._bump(cursor)

    def _insert(self, cursor, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must be the same length")
        statement = sql.SQL(
            """
            INSERT INTO {} (id, document, embedding, metadata)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE
            SET document = EXCLUDED.document,
                embedding = EXCLUDED.embedding,
                metadata = EXCLUDED.metadata
            """
        ).format(sql.Identifier(self._table))
        rows = [
            (chunk.id, chunk.text, Vector(embedding), Json(chunk.metadata))
            for chunk, embedding in zip(chunks, embeddings, strict=True)
        ]
        if rows:
            cursor.executemany(statement, rows)

    def next_version(self) -> int:
        with self._reading() as conn:
            row = conn.execute("SELECT nextval('contextly_source_versions')").fetchone()
        assert row is not None
        return int(row[0])

    def source_state(self, source: str, tenant: str) -> SourceState | None:
        with self._reading() as conn:
            row = conn.execute(
                "SELECT version, fingerprint FROM contextly_sources"
                " WHERE collection = %s AND tenant = %s AND source = %s",
                (self._table, tenant, source),
            ).fetchone()
        return SourceState(int(row[0]), str(row[1])) if row else None

    def can_replace(self, source: str, tenant: str, groups: tuple[str, ...]) -> bool:
        with self._reading() as conn, conn.cursor() as cursor:
            return self._can_replace(cursor, source, tenant, groups)

    def _can_replace(self, cursor, source: str, tenant: str, groups: tuple[str, ...]) -> bool:
        owned = MetadataFilter(source=source, tenant=tenant)
        visible = MetadataFilter(source=source, tenant=tenant, groups=groups)
        return self._matching(cursor, owned) == self._matching(cursor, visible)

    def confirm_source(self, source: str, tenant: str, version: int, fingerprint: str) -> bool:
        with self._writing() as cursor:
            cursor.execute(
                "UPDATE contextly_sources SET version = %s WHERE collection = %s AND tenant = %s"
                " AND source = %s AND fingerprint = %s AND version <= %s",
                (version, self._table, tenant, source, fingerprint, version),
            )
            return cursor.rowcount == 1

    def replace_source(
        self,
        source: str,
        tenant: str,
        chunks: list[Chunk],
        embeddings: list[list[float]],
        version: int,
        fingerprint: str = "",
        writer_groups: tuple[str, ...] | None = None,
    ) -> WriteOutcome:
        with self._writing() as cursor:
            self._lock_source(cursor, source, tenant)
            if writer_groups is not None and not self._can_replace(cursor, source, tenant, writer_groups):
                raise SourceForbidden(f"{source} exists with an ACL you cannot read")
            if self._written_after(cursor, source, tenant, version):
                return "superseded"
            self._delete(cursor, MetadataFilter(source=source, tenant=tenant))
            self._insert(cursor, chunks, embeddings)
            self._record_source(cursor, source, tenant, version, fingerprint)
            self._bump(cursor)
        return "indexed"

    def delete_source(
        self, source: str, tenant: str | None = None, groups: tuple[str, ...] | None = None
    ) -> int:
        if not source:
            return 0  # an empty filter would match every document
        # Taken before any wait: an upload accepted while this delete waits is newer and must win.
        version = self.next_version()
        deleted = 0
        with self._write_lock:
            for owner in [tenant] if tenant is not None else self._tenants_of(source):
                with self._writing() as cursor:
                    self._lock_source(cursor, source, owner or "")
                    if self._written_after(cursor, source, owner or "", version):
                        continue
                    removed = self._delete(
                        cursor, MetadataFilter(source=source, tenant=owner, groups=groups), untenanted=owner is None
                    )
                    if removed:
                        self._record_source(cursor, source, owner or "", version, "")
                        self._bump(cursor)
                    deleted += removed
        return deleted

    def _tenants_of(self, source: str) -> list[str | None]:
        """`None` stands for chunks stored before chunks had a tenant."""
        with self._writing() as cursor:
            cursor.execute(
                sql.SQL("SELECT DISTINCT metadata->>'tenant_id' FROM {} WHERE metadata->>'source' = %s ORDER BY 1").format(
                    sql.Identifier(self._table)
                ),
                (source,),
            )
            return [row[0] for row in cursor.fetchall()]

    def _written_after(self, cursor, source: str, tenant: str, version: int) -> bool:
        cursor.execute(
            "SELECT version FROM contextly_sources WHERE collection = %s AND tenant = %s AND source = %s",
            (self._table, tenant, source),
        )
        row = cursor.fetchone()
        return row is not None and int(row[0]) > version

    def _lock_source(self, cursor, source: str, tenant: str) -> None:
        """Hold this source until the transaction ends, across every process on the database."""
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            ("contextly:source:" + json.dumps([self._table, tenant, source]),),
        )

    def _matching(self, cursor, filters: MetadataFilter) -> int:
        where_sql, params = filters.to_sql()
        cursor.execute(
            sql.SQL("SELECT COUNT(*) FROM {} WHERE {}").format(sql.Identifier(self._table), sql.SQL(where_sql)), params
        )
        return int(cursor.fetchone()[0])

    def _delete(self, cursor, filters: MetadataFilter, untenanted: bool = False) -> int:
        where_sql, params = filters.to_sql()
        if untenanted:
            where_sql += " AND metadata->>'tenant_id' IS NULL"
        cursor.execute(
            sql.SQL("DELETE FROM {} WHERE {}").format(sql.Identifier(self._table), sql.SQL(where_sql)), params
        )
        return max(cursor.rowcount, 0)

    def _record_source(self, cursor, source: str, tenant: str, version: int, fingerprint: str) -> None:
        cursor.execute(
            """
            INSERT INTO contextly_sources (collection, tenant, source, version, fingerprint)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (collection, tenant, source) DO UPDATE
            SET version = EXCLUDED.version, fingerprint = EXCLUDED.fingerprint
            """,
            (self._table, tenant, source, version, fingerprint),
        )

    def revision(self) -> int:
        with self._reading() as conn:
            row = conn.execute(
                "SELECT revision FROM contextly_revisions WHERE name = %s", (self._table,)
            ).fetchone()
        return int(row[0]) if row else 0

    def _bump(self, cursor) -> None:
        cursor.execute(
            "INSERT INTO contextly_revisions (name, revision) VALUES (%s, 1) "
            "ON CONFLICT (name) DO UPDATE SET revision = contextly_revisions.revision + 1",
            (self._table,),
        )

    def reset(self) -> Path:
        """Drop this collection's table. Other collections in the database stay."""
        with self._write_lock, self._lock:
            with self._writing() as cursor:
                cursor.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(self._table)))
                cursor.execute("DELETE FROM contextly_collections WHERE name = %s", (self._table,))
                cursor.execute("DELETE FROM contextly_sources WHERE collection = %s", (self._table,))
                self._bump(cursor)
            self.close()
            self._connect()
            self._open_collection()
        return Path(f"pgvector:{self.settings.collection_name}")

    def search(
        self,
        query: str,
        filters: MetadataFilter | None = None,
        candidate_k: int | None = None,
    ) -> list[RetrievedChunk]:
        total = self.count()
        if total == 0:
            return []
        limit = min(candidate_k or self.settings.candidate_k, total)
        where_sql, where_params = filters.to_sql() if filters else ("", [])
        embedding = Vector(self.embedder.embed_query(query))
        statement = sql.SQL(
            """
            SELECT id, document, metadata, (embedding <=> %s) AS distance
            FROM {table}
            {where}
            ORDER BY embedding <=> %s
            LIMIT %s
            """
        ).format(
            table=sql.Identifier(self._table),
            where=sql.SQL("WHERE " + where_sql) if where_sql else sql.SQL(""),
        )
        params: list[object] = [embedding, *where_params, embedding, limit]
        relaxed = bool(where_sql) and self._iterative_scan
        with self._reading() as conn, conn.transaction():
            ef_search = int(self.settings.hnsw_search_ef)
            conn.execute(f"SET LOCAL hnsw.ef_search = {ef_search}")
            if relaxed:
                # Without this, HNSW returns ef_search neighbors and the WHERE
                # clause filters them afterwards, so a small tenant or ACL slice
                # can come back short or empty. Iterative scans keep walking the
                # graph until enough rows pass the filter (pgvector >= 0.8).
                conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
            rows = conn.execute(statement, params).fetchall()
        if relaxed:
            # relaxed_order does not guarantee distance order; sort in Python.
            rows = sorted(rows, key=lambda row: float(row[3]) if row[3] is not None else 1.0)
        hits: list[RetrievedChunk] = []
        for chunk_id, document, metadata, distance in rows:
            similarity = 1.0 - float(distance if distance is not None else 1.0)
            hits.append(
                RetrievedChunk(
                    id=str(chunk_id),
                    text=document or "",
                    metadata=_metadata(metadata),
                    score=similarity,
                )
            )
        return hits

    def scan(self, filters: MetadataFilter | None = None) -> list[RetrievedChunk]:
        where_sql, where_params = filters.to_sql() if filters else ("", [])
        statement = sql.SQL("SELECT id, document, metadata FROM {table} {where} ORDER BY id").format(
            table=sql.Identifier(self._table),
            where=sql.SQL("WHERE " + where_sql) if where_sql else sql.SQL(""),
        )
        with self._reading() as conn:
            rows = conn.execute(statement, where_params).fetchall()
        return [
            RetrievedChunk(id=str(chunk_id), text=document or "", metadata=_metadata(metadata), score=0.0)
            for chunk_id, document, metadata in rows
        ]


def _table_name(collection: str) -> str:
    raw = "".join(char if char.isalnum() else "_" for char in collection.lower()).strip("_")
    raw = raw or "docs"
    if raw[0].isdigit():
        raw = f"c_{raw}"
    return f"ctx_{raw}"[:63]


def _index_name(table: str) -> str:
    return f"{table}_hnsw"[:63]


def _table_exists(conn, table: str) -> bool:
    row = conn.execute("SELECT to_regclass(quote_ident(%s)) IS NOT NULL", (table,)).fetchone()
    return bool(row and row[0])


def _metadata(value: object) -> dict:
    if not isinstance(value, dict):
        return {}
    cleaned: dict = {}
    for key, item in value.items():
        if isinstance(item, list):
            cleaned[str(key)] = [str(part) for part in item]
        elif isinstance(item, (str, int, float, bool)):
            cleaned[str(key)] = item
        elif item is None:
            continue
        else:
            cleaned[str(key)] = str(item)
    return cleaned


def _version(text: str) -> tuple[int, ...]:
    parts = []
    for piece in str(text).split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)
