"""Document loading and pluggable chunking."""

from contextly.ingestion.chunker import chunk_document
from contextly.ingestion.loaders import load_document, load_path
from contextly.ingestion.pipeline import ingest_path
from contextly.ingestion.strategies import (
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
