"""Content-addressed embedding cache.

Vectors are keyed by embedder name and the SHA-256 of the text, so the same
passage is embedded once per model, ever. Re-ingesting an unchanged corpus,
re-running a benchmark, or building a second chunker over the same sentences
costs no embedding calls. The wrapper keeps the inner embedder's name and
width, so a collection cannot tell a cached vector from a fresh one.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from array import array
from pathlib import Path

from contextly.indexing.embeddings import Embedder


class CachedEmbedder:
    def __init__(self, inner: Embedder, path: Path) -> None:
        self.inner = inner
        self.name = inner.name
        self.dim = inner.dim
        # The provider name alone is not enough: "gemini" covers several models and widths.
        self.identity = f"{inner.name}|{getattr(inner, 'model_name', '')}|{inner.dim}"
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS vectors (model TEXT, digest TEXT, vector BLOB, PRIMARY KEY (model, digest))"
        )
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        digests = [_digest(text) for text in texts]
        found = self._lookup(set(digests))
        missing = [index for index, digest in enumerate(digests) if digest not in found]
        if missing:
            fresh = self.inner.embed_documents([texts[index] for index in missing])
            rows = [(self.identity, digests[index], array("f", vector).tobytes()) for index, vector in zip(missing, fresh, strict=True)]
            with self._lock, self._conn:
                self._conn.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?, ?)", rows)
            for index, vector in zip(missing, fresh, strict=True):
                found[digests[index]] = array("f", vector).tolist()
        self.hits += len(texts) - len(missing)
        self.misses += len(missing)
        return [found[digest] for digest in digests]

    def embed_query(self, text: str) -> list[float]:
        return self.inner.embed_query(text)

    def _lookup(self, digests: set[str]) -> dict[str, list[float]]:
        found: dict[str, list[float]] = {}
        ordered = sorted(digests)
        with self._lock:
            for start in range(0, len(ordered), 500):
                batch = ordered[start : start + 500]
                marks = ",".join("?" * len(batch))
                for digest, blob in self._conn.execute(
                    f"SELECT digest, vector FROM vectors WHERE model = ? AND digest IN ({marks})", [self.identity, *batch]
                ):
                    vector = array("f", blob).tolist()
                    if len(vector) == self.dim:
                        found[digest] = vector
        return found


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
