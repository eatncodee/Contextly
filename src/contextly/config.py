"""Runtime settings for ingestion and generation."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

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


DEFAULT_GEMINI_MODEL = "models/gemini-embedding-001"

@dataclass(frozen=True)
class Settings:
    """Configuration shared by the index, the retriever, and the generator.

    `GEMINI_API_KEY` is the preferred name. `key` is still read so an
    environment copied from the voice assistant keeps working.
    """

    gemini_api_key: str | None = None
    embedding_provider: str = "auto"
    embedding_model: str = DEFAULT_GEMINI_MODEL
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
    retriever: str = "dense"
    reranker: str = "hybrid"
    generator: str = "auto"
    answer_prompt: str = "answer@v2"
    rewrite_prompt: str = "rewrite@v1"
    rrf_k: int = 60
    embedding_cache_path: Path | None = None
    rerank_cache_path: Path | None = None  # `gate` only: cached scores would make `bench` latencies wrong
    agent_planner: str = "auto"
    agent_max_steps: int = 4
    agent_memory_path: Path = Path(".contextly/agent.db")
    stale_after_days: int = 365
    api_keys_file: Path | None = None
    rate_limit_per_minute: int = 60
    max_upload_bytes: int = 20_000_000
    job_queue: str = "local"
    redis_url: str | None = None
    upload_dir: Path = Path(".contextly/uploads")
    max_queued_jobs: int = 200
    embed_threads: int = 0  # per process, for the local model; 0 uses every core
    abstention: str = "none"
    abstain_threshold: float = 0.0
    llm_timeout_s: float = 20.0
    llm_max_attempts: int = 3
    breaker_failures: int = 5
    breaker_reset_s: float = 30.0
    max_output_tokens: int = 512
    max_request_tokens: int | None = 12000
    max_request_cost_usd: float | None = 0.02
    input_cost_per_mtok: float = 0.30
    output_cost_per_mtok: float = 2.50
    local_embedding_model: str = "BAAI/bge-small-en-v1.5"
    cross_encoder_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    model_cache_dir: Path = Path.home() / ".cache" / "contextly" / "models"
    profile: str = ""
    parent_chunk_size: int = 2000
    child_chunk_size: int = 400
    child_chunk_overlap: int = 50
    semantic_breakpoint_percentile: int = 80
    agentic_propositions: str = "sentences"
    query_log_path: Path | None = None
    log_level: str | None = None
    log_format: str = "text"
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
            embedding_model=os.getenv("EMBEDDING_MODEL", DEFAULT_GEMINI_MODEL),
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
            retriever=os.getenv("RETRIEVER", "dense").strip().lower() or "dense",
            reranker=os.getenv("RERANKER", "hybrid").strip().lower() or "hybrid",
            generator=os.getenv("GENERATOR", "auto").strip().lower() or "auto",
            answer_prompt=os.getenv("ANSWER_PROMPT", "answer@v2").strip() or "answer@v2",
            abstention=os.getenv("ABSTENTION", "none").strip().lower() or "none",
            stale_after_days=_env_int("STALE_AFTER_DAYS", 365),
            embedding_cache_path=Path(os.environ["EMBEDDING_CACHE_PATH"]) if os.getenv("EMBEDDING_CACHE_PATH") else None,
            api_keys_file=Path(os.environ["API_KEYS_FILE"]) if os.getenv("API_KEYS_FILE") else None,
            rate_limit_per_minute=_env_int("RATE_LIMIT_PER_MINUTE", 60),
            max_upload_bytes=_env_int("MAX_UPLOAD_BYTES", 20_000_000),
            job_queue=(_env_text("JOB_QUEUE") or "local").lower(),
            redis_url=_env_text("REDIS_URL"),
            upload_dir=Path(_env_text("UPLOAD_DIR") or ".contextly/uploads"),
            max_queued_jobs=_env_int("MAX_QUEUED_JOBS", 200),
            embed_threads=_env_int("EMBED_THREADS", 0),
            abstain_threshold=float(os.getenv("ABSTAIN_THRESHOLD", "0") or 0),
            max_request_tokens=_env_int("MAX_REQUEST_TOKENS", 12000),
            max_request_cost_usd=float(os.getenv("MAX_REQUEST_COST_USD", "0.02") or 0.02),
            parent_chunk_size=_env_int("PARENT_CHUNK_SIZE", 2000),
            child_chunk_size=_env_int("CHILD_CHUNK_SIZE", 400),
            child_chunk_overlap=_env_int("CHILD_CHUNK_OVERLAP", 50),
            semantic_breakpoint_percentile=_env_int("SEMANTIC_BREAKPOINT_PERCENTILE", 80),
            agentic_propositions=os.getenv("AGENTIC_PROPOSITIONS", "sentences").strip().lower()
            or "sentences",
            query_log_path=Path(os.environ["QUERY_LOG_PATH"]) if os.getenv("QUERY_LOG_PATH") else None,
            log_level=_env_text("LOG_LEVEL"),
            log_format=_env_text("LOG_FORMAT") or "text",
            langfuse_public_key=os.getenv("LANGFUSE_PUBLIC_KEY") or None,
            langfuse_secret_key=os.getenv("LANGFUSE_SECRET_KEY") or None,
            langfuse_host=os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com"),
        )

    def with_profile(self, path: Path) -> Settings:
        """Overlay a TOML profile. Keys the profile sets win over the environment.

        Tables are only for readability: `[retrieve] candidate_k = 30` and a
        top-level `candidate_k = 30` mean the same thing. An unknown key raises
        so a typo cannot silently fall back to a default.
        """
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        overrides = _flatten_profile(raw, Path(path))
        overrides.setdefault("profile", str(overrides.pop("name", Path(path).stem)))
        overrides.pop("description", None)
        known = {item.name: item for item in fields(self)}
        unknown = sorted(set(overrides) - set(known))
        if unknown:
            raise ValueError(f"Profile {path} sets unknown settings: {', '.join(unknown)}")
        coerced: dict[str, Any] = {}
        for key, value in overrides.items():
            if key in {"chroma_path", "query_log_path", "model_cache_dir", "api_keys_file", "agent_memory_path", "embedding_cache_path", "rerank_cache_path", "upload_dir"} and value is not None:
                value = Path(value)
            coerced[key] = value
        return replace(self, **coerced)

    def resolved_generator(self) -> str:
        if self.generator == "auto":
            return "gemini" if self.gemini_api_key else "extractive"
        return self.generator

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


def load_settings(profile: Path | str | None = None) -> Settings:
    """Environment settings, overlaid by `profile` or the `PROFILE` variable."""
    settings = Settings.from_env()
    chosen = profile or _env_text("PROFILE")
    return settings.with_profile(Path(chosen)) if chosen else settings


def _flatten_profile(raw: dict[str, Any], path: Path) -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in raw.items():
        items = value.items() if isinstance(value, dict) else [(key, value)]
        for inner_key, inner_value in items:
            if isinstance(inner_value, dict):
                raise ValueError(f"Profile {path}: nested table '{key}.{inner_key}' is not supported")
            if inner_key in flat:
                raise ValueError(f"Profile {path} sets '{inner_key}' twice")
            flat[inner_key] = inner_value
    return flat
