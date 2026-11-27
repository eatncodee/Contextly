"""Runtime settings for ingestion and generation."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _env_text(name: str) -> str | None:
    raw = os.getenv(name)
    if raw is None:
        return None
    text = raw.strip().strip('"').strip("'")
    return text or None


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


@dataclass(frozen=True)
class Settings:
    """Configuration shared by the index, the retriever, and the generator.

    `GEMINI_API_KEY` is the preferred name. `key` is still read so an
    environment copied from the voice assistant keeps working.
    """

    gemini_api_key: str | None = None
    embedding_provider: str = "auto"
    embedding_model: str = "models/gemini-embedding-001"
    embedding_dim_gemini: int = 768
    chat_model: str = "gemini-2.5-flash"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    chroma_path: Path = Path("./chroma_db")
    database_url: str | None = None
    vector_store: str = "auto"
    collection_name: str = "docs"
    chunk_size: int = 800
    chunk_overlap: int = 120
    top_k: int = 5
    candidate_k: int = 20
    hnsw_space: str = "cosine"
    hnsw_m: int = 16
    hnsw_construction_ef: int = 200
    hnsw_search_ef: int = 100
    rerank_semantic_weight: float = 0.60
    rerank_bm25_weight: float = 0.30
    rerank_section_weight: float = 0.10
    mmr_lambda: float = 0.7
    chunker: str = "section"
    query_rewrite: str = "off"
    parent_chunk_size: int = 2000
    child_chunk_size: int = 400
    child_chunk_overlap: int = 50
    semantic_breakpoint_percentile: int = 80
    agentic_propositions: str = "sentences"
    query_log_path: Path | None = None
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    @classmethod
    def from_env(cls) -> Settings:
        key = os.getenv("GEMINI_API_KEY") or os.getenv("key") or None  # noqa: SIM112 - voice-assistant alias
        if key is not None and key.strip() == "":
            key = None
        provider = os.getenv("EMBEDDING_PROVIDER", "auto").strip().lower()
        return cls(
            gemini_api_key=key,
            embedding_provider=provider,
            embedding_model=os.getenv("EMBEDDING_MODEL", "models/gemini-embedding-001"),
            chat_model=os.getenv("CHAT_MODEL", "gemini-2.5-flash"),
            chroma_path=Path(os.getenv("CHROMA_PATH", "./chroma_db")),
            database_url=_env_text("DATABASE_URL") or _env_text("PGVECTOR_URL"),
            vector_store=os.getenv("VECTOR_STORE", "auto").strip().lower() or "auto",
            collection_name=os.getenv("COLLECTION_NAME", "docs"),
            chunk_size=_env_int("CHUNK_SIZE", 800),
            chunk_overlap=_env_int("CHUNK_OVERLAP", 120),
            top_k=_env_int("TOP_K", 5),
            candidate_k=_env_int("CANDIDATE_K", 20),
            hnsw_m=_env_int("HNSW_M", 16),
            hnsw_construction_ef=_env_int("HNSW_CONSTRUCTION_EF", 200),
            hnsw_search_ef=_env_int("HNSW_SEARCH_EF", 100),
            chunker=os.getenv("CHUNKER", "fixed").strip().lower() or "fixed",
            query_rewrite=os.getenv("QUERY_REWRITE", "off").strip().lower() or "off",
            parent_chunk_size=_env_int("PARENT_CHUNK_SIZE", 2000),
            child_chunk_size=_env_int("CHILD_CHUNK_SIZE", 400),
            child_chunk_overlap=_env_int("CHILD_CHUNK_OVERLAP", 50),
            semantic_breakpoint_percentile=_env_int("SEMANTIC_BREAKPOINT_PERCENTILE", 80),
            agentic_propositions=os.getenv("AGENTIC_PROPOSITIONS", "sentences").strip().lower()
            or "sentences",
            query_log_path=Path(os.environ["QUERY_LOG_PATH"]) if os.getenv("QUERY_LOG_PATH") else None,
            langfuse_public_key=os.getenv("LANGFUSE_PUBLIC_KEY") or None,
            langfuse_secret_key=os.getenv("LANGFUSE_SECRET_KEY") or None,
            langfuse_host=os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com"),
        )

    def resolved_embedding_provider(self) -> str:
        if self.embedding_provider == "auto":
            return "gemini" if self.gemini_api_key else "local-hash"
        return self.embedding_provider

    def resolved_vector_store(self) -> str:
        """`pgvector` when a database URL is configured, otherwise Chroma.

        `VECTOR_STORE=chroma` keeps the local index even if a URL is present.
        `VECTOR_STORE=pgvector` requires `DATABASE_URL` and does not fall back.
        """
        choice = (self.vector_store or "auto").strip().lower()
        if choice == "auto":
            return "pgvector" if self.database_url else "chroma"
        if choice == "pgvector":
            if not self.database_url:
                raise ValueError(
                    "VECTOR_STORE=pgvector requires DATABASE_URL. "
                    "Leave VECTOR_STORE=auto until the Postgres connection string is set."
                )
            return "pgvector"
        if choice == "chroma":
            return "chroma"
        raise ValueError(
            f"Unknown vector store '{choice}'. Use auto, chroma, or pgvector."
        )
