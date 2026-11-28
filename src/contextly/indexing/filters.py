"""Metadata filters translated into the vector store's predicate.

Filters run before the ANN probe so the index only searches eligible rows.
Chroma receives `to_where`. pgvector receives `to_sql`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class MetadataFilter:
    source: str | list[str] | None = None
    file_type: str | None = None
    section: str | None = None
    section_level_max: int | None = None
    page_min: int | None = None
    page_max: int | None = None
    tenant: str | None = None
    groups: tuple[str, ...] | None = None

    def is_empty(self) -> bool:
        return self.to_where() is None

    def to_where(self) -> dict | None:
        clauses: list[dict] = []
        if isinstance(self.source, list):
            if self.source:
                clauses.append({"source": {"$in": list(self.source)}})
        elif self.source:
            clauses.append({"source": self.source})
        if self.file_type:
            clauses.append({"file_type": self.file_type})
        if self.section:
            # Chroma's metadata `$contains` tests membership in a list, not a
            # substring. `section_titles` stores each heading in the path.
            clauses.append({"section_titles": {"$contains": self.section.lower()}})
        if self.section_level_max is not None:
            clauses.append({"section_level": {"$lte": self.section_level_max}})
        if self.page_min is not None:
            clauses.append({"page_start": {"$gte": self.page_min}})
        if self.page_max is not None:
            clauses.append({"page_end": {"$lte": self.page_max}})
        if self.tenant is not None:
            clauses.append({"tenant_id": self.tenant})
        if self.groups is not None:
            allowed = [{"acl": {"$contains": group}} for group in _acl_terms(self.groups)]
            clauses.append(allowed[0] if len(allowed) == 1 else {"$or": allowed})
        if not clauses:
            return None
        if len(clauses) == 1:
            return clauses[0]
        return {"$and": clauses}

    def to_sql(self) -> tuple[str, list[object]]:
        """WHERE body and bound parameters. Empty string when the filter is open."""
        clauses: list[str] = []
        params: list[object] = []
        if isinstance(self.source, list):
            if self.source:
                clauses.append("metadata->>'source' = ANY(%s)")
                params.append(list(self.source))
        elif self.source:
            clauses.append("metadata->>'source' = %s")
            params.append(self.source)
        if self.file_type:
            clauses.append("metadata->>'file_type' = %s")
            params.append(self.file_type)
        if self.section:
            clauses.append("metadata->'section_titles' @> %s::jsonb")
            params.append(json.dumps([self.section.lower()]))
        if self.section_level_max is not None:
            clauses.append("(metadata->>'section_level')::int <= %s")
            params.append(self.section_level_max)
        if self.page_min is not None:
            clauses.append("(metadata->>'page_start')::int >= %s")
            params.append(self.page_min)
        if self.page_max is not None:
            clauses.append("(metadata->>'page_end')::int <= %s")
            params.append(self.page_max)
        if self.tenant is not None:
            clauses.append("metadata->>'tenant_id' = %s")
            params.append(self.tenant)
        if self.groups is not None:
            clauses.append("metadata->'acl' ?| %s")
            params.append(_acl_terms(self.groups))
        if not clauses:
            return "", []
        return " AND ".join(clauses), params

    def as_dict(self) -> dict[str, str | int | float | bool | list[str]]:
        raw: dict[str, str | int | float | bool | list[str]] = {}
        if isinstance(self.source, list):
            raw["source"] = ",".join(self.source)
        elif self.source:
            raw["source"] = self.source
        if self.file_type:
            raw["file_type"] = self.file_type
        if self.section:
            raw["section"] = self.section
        if self.section_level_max is not None:
            raw["section_level_max"] = self.section_level_max
        if self.page_min is not None:
            raw["page_min"] = self.page_min
        if self.page_max is not None:
            raw["page_max"] = self.page_max
        if self.tenant is not None:
            raw["tenant"] = self.tenant
        if self.groups is not None:
            raw["groups"] = list(self.groups)
        return raw


PUBLIC_ACL = "*"


def _acl_terms(groups: tuple[str, ...]) -> list[str]:
    """A chunk is visible when its ACL holds `*` or any of the caller's groups."""
    return sorted({PUBLIC_ACL, *(group.strip().lower() for group in groups if group.strip())})


def parse_filter_expression(expression: str) -> MetadataFilter:
    """Parse `source:handbook.md section:Refund file_type:md`.

    Values are a single token. Use the `MetadataFilter` fields directly when
    a section name contains spaces.
    """
    source: str | None = None
    file_type: str | None = None
    section: str | None = None
    section_level_max: int | None = None
    page_min: int | None = None
    page_max: int | None = None
    for token in expression.split():
        if ":" not in token:
            continue
        key, value = token.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if key == "source":
            source = value
        elif key in {"file_type", "type"}:
            file_type = value
        elif key == "section":
            section = value
        elif key == "section_level_max":
            section_level_max = int(value)
        elif key == "page_min":
            page_min = int(value)
        elif key == "page_max":
            page_max = int(value)
    return MetadataFilter(
        source=source,
        file_type=file_type,
        section=section,
        section_level_max=section_level_max,
        page_min=page_min,
        page_max=page_max,
    )
