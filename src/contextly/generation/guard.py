"""Citation verification for model-written answers.

A citation is `[source | section_path | chunk_index]`. It is valid only when
its source and chunk index name a chunk that was actually retrieved for this
question. The guard never invents a citation: an uncited claim is reported,
not patched with the top chunk's label, because that would manufacture
provenance the reader would trust.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from contextly.domain import RetrievedChunk
from contextly.text import content_tokens, sentences

_CITATION = re.compile(r"\[([^\[\]|]+)\|([^\[\]|]*)\|\s*(\d+)\s*\]")


@dataclass
class CitationCheck:
    text: str
    used_ids: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    uncited: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.used_ids) and not self.invalid and not self.uncited


def check_citations(answer: str, chunks: list[RetrievedChunk]) -> CitationCheck:
    """Validate every citation, drop invalid ones from the text, and list uncited claims."""
    by_key = {
        (str(chunk.metadata.get("source", "")).strip(), _as_int(chunk.metadata.get("chunk_index"))): chunk
        for chunk in chunks
    }
    check = CitationCheck(text=answer)

    def resolve(match: re.Match[str]) -> str:
        key = (match.group(1).strip(), int(match.group(3)))
        chunk = by_key.get(key)
        if chunk is None:
            check.invalid.append(match.group(0))
            return ""
        if chunk.id not in check.used_ids:
            check.used_ids.append(chunk.id)
        return f"[{chunk.citation}]"

    check.text = re.sub(r"[ \t]+([.,;:!?])", r"\1", _CITATION.sub(resolve, answer)).strip()
    for sentence in sentences(check.text):
        if content_tokens(sentence) and not _CITATION.search(sentence):
            check.uncited.append(sentence)
    return check


def _as_int(value: object) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return -1
