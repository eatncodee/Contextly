"""Flag cited passages that may be out of date.

Two signals, both cheap and explainable:
- age: the source file was last updated more than `stale_after_days` ago;
- deprecation: the cited passage itself says the feature is deprecated,
  removed, or replaced.

Warnings travel with the answer. They never change it: the reader decides
whether an old or deprecated source is still good enough.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime

from contextly.domain import RetrievedChunk

_DEPRECATED = re.compile(
    r"\b(deprecated|(?:(?:is|was|been) )?removed in v?\d+(?:\.\d+)*|(?:is|was|been) removed|"
    r"no longer (?:supported|available|served)|"
    r"use [^.]{1,40} instead)\b",
    re.IGNORECASE,
)


def freshness_warnings(
    cited: Sequence[RetrievedChunk], stale_after_days: int, now: datetime | None = None
) -> list[str]:
    now = now or datetime.now(UTC)
    warnings: list[str] = []
    seen_sources: set[str] = set()
    for chunk in cited:
        source = str(chunk.metadata.get("source", ""))
        updated = _parse(chunk.metadata.get("doc_updated_at"))
        if updated is not None and source not in seen_sources:
            age = (now - updated).days
            if age > stale_after_days:
                warnings.append(
                    f"{source} was last updated {updated:%Y-%m-%d} ({age} days ago); confirm it is still current."
                )
            seen_sources.add(source)
        match = _DEPRECATED.search(chunk.text)
        if match:
            warnings.append(f"[{chunk.citation}] mentions '{match.group(0)}'; the feature may be deprecated or changed.")
    return warnings


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
