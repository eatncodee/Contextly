"""Phase 1: turn files into chunks.

Loaders read pages and do not chunk. Chunkers cut those pages and attach
metadata. `ingest_path` is the only function here that embeds and writes.
"""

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
