"""Document loading and pluggable chunking."""

from multiagent_ai.ingestion.chunker import chunk_document
from multiagent_ai.ingestion.loaders import load_document, load_path
from multiagent_ai.ingestion.pipeline import ingest_path
from multiagent_ai.ingestion.strategies import (
    BUILTIN_CHUNKERS,
    ChunkingStrategy,
    build_chunker,
    register_chunker,
)

__all__ = [
    "BUILTIN_CHUNKERS",
    "ChunkingStrategy",
    "build_chunker",
    "chunk_document",
    "ingest_path",
    "load_document",
    "load_path",
    "register_chunker",
]
