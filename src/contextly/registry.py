"""Named builders for swappable pipeline stages.

Each stage (embedder, retriever, reranker, generator, ...) owns one
`Registry`. A profile or setting names an implementation; the composition
root asks the registry to build it. Callers never branch on strategy names.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class UnknownComponent(ValueError):
    pass


class Registry[T]:
    def __init__(self, kind: str) -> None:
        self.kind = kind
        self._builders: dict[str, Callable[..., T]] = {}

    def register(self, name: str, builder: Callable[..., T]) -> None:
        key = _key(name)
        if not key:
            raise ValueError(f"{self.kind} name must not be empty")
        self._builders[key] = builder

    def build(self, name: str, *args: Any, **kwargs: Any) -> T:
        builder = self._builders.get(_key(name))
        if builder is None:
            raise UnknownComponent(
                f"unknown {self.kind} '{name}'. Known: {', '.join(self.names())}"
            )
        return builder(*args, **kwargs)

    def unregister(self, name: str) -> None:
        self._builders.pop(_key(name), None)

    def names(self) -> list[str]:
        return sorted(self._builders)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and _key(name) in self._builders


def _key(name: str) -> str:
    return name.strip().lower()
