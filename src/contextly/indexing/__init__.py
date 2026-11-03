"""Vectors and the approximate nearest-neighbor index.

Embeddings turn text into a vector. Filters decide which rows may be searched.
`open_store` returns the Chroma or pgvector adapter. This package does not
chunk files or write answers.
"""

from contextly.indexing.base import IndexMismatch, open_store
from contextly.indexing.embeddings import build_embedder
from contextly.indexing.filters import MetadataFilter

__all__ = ["IndexMismatch", "MetadataFilter", "build_embedder", "open_store"]
