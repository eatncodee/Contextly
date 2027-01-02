"""Cross-encoder scores remembered between runs, for the CI gate.

Old scores would hide a regression, so the key covers everything that can change
one: the question, the passage, the model's files, the libraries that run it, and
the reranker's own code. A change to any of the last three scores everything
again. A change to chunking, retrieval, or the golden set asks for new pairs, and
only those reach the model.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from collections.abc import Iterable
from importlib.metadata import version
from pathlib import Path
from typing import Any, Protocol


class PairScorer(Protocol):
    def rerank(self, query: str, documents: list[str], **kwargs: Any) -> Iterable[float]: ...


def scorer_identity(model_dir: Path, code: Path) -> str:
    """`model_dir` by content: its files come from an unpinned download, so the model's name is not enough."""
    digest = hashlib.sha256(code.read_bytes())
    for library in ("fastembed", "onnxruntime", "tokenizers"):
        digest.update(f"{library} {version(library)}\n".encode())
    for file in sorted(path for path in model_dir.rglob("*") if path.is_file()):
        with file.open("rb") as handle:
            digest.update(f"{file.relative_to(model_dir)} {hashlib.file_digest(handle, 'sha256').hexdigest()}\n".encode())
    return digest.hexdigest()


class CachedScorer:
    def __init__(self, inner: PairScorer, identity: str, path: Path) -> None:
        self._inner = inner
        self._identity = identity
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.execute("CREATE TABLE IF NOT EXISTS scores (digest TEXT PRIMARY KEY, score REAL)")
        self._lock = threading.Lock()

    def rerank(self, query: str, documents: list[str], **kwargs: Any) -> list[float]:
        digests = [self._digest(query, text) for text in documents]
        marks = ",".join("?" * len(digests))
        with self._lock:
            known = dict(self._conn.execute(f"SELECT digest, score FROM scores WHERE digest IN ({marks})", digests))
        missing = [index for index, digest in enumerate(digests) if digest not in known]
        if missing:
            fresh = self._inner.rerank(query, [documents[index] for index in missing], **kwargs)
            rows = [(digests[index], float(value)) for index, value in zip(missing, fresh, strict=True)]
            with self._lock, self._conn:
                self._conn.executemany("INSERT OR REPLACE INTO scores VALUES (?, ?)", rows)
            known.update(rows)
        return [known[digest] for digest in digests]

    def _digest(self, query: str, text: str) -> str:
        parts = (self._identity, query, text)
        return hashlib.sha256("".join(f"{len(part)}:{part}" for part in parts).encode("utf-8")).hexdigest()
