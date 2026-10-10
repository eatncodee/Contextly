"""Document loading and section-aware chunking."""

from multiagent_ai.ingestion.chunker import chunk_document
from multiagent_ai.ingestion.loaders import load_document, load_path
from multiagent_ai.ingestion.pipeline import ingest_path

__all__ = ["chunk_document", "ingest_path", "load_document", "load_path"]
