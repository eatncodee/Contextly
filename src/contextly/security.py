"""Who is asking, and what they may see.

A `Principal` is resolved from an API key. Its tenant and groups are merged
into every query's metadata filter, so isolation is enforced by the vector
store's `where` clause before the ANN probe. A caller cannot widen its own
scope by sending a filter, because `scope` overwrites the tenant and groups.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, field, replace
from pathlib import Path

from contextly.indexing.filters import MetadataFilter

DEFAULT_TENANT = "public"


@dataclass(frozen=True)
class Principal:
    tenant: str = DEFAULT_TENANT
    groups: tuple[str, ...] = ()
    key_id: str = "anonymous"
    can_write: bool = False
    # Identifies the key itself. `key_id` is a label from the key file, and two keys can share one.
    key_digest: str = field(default="", repr=False)


ANONYMOUS = Principal()


def scope(filters: MetadataFilter | None, principal: Principal) -> MetadataFilter:
    return replace(filters or MetadataFilter(), tenant=principal.tenant, groups=principal.groups)


class KeyRing:
    """API keys loaded from a JSON file: {"<key>": {"tenant": "...", "groups": [...], "write": true}}.

    Keys are held only as SHA-256 digests and compared in constant time.
    """

    def __init__(self, entries: dict[str, Principal]) -> None:
        self._by_digest = {
            _digest(key): replace(principal, key_digest=_digest(key)) for key, principal in entries.items()
        }

    @classmethod
    def from_file(cls, path: Path) -> KeyRing:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        entries: dict[str, Principal] = {}
        for index, (key, spec) in enumerate(raw.items()):
            if not isinstance(key, str) or len(key) < 16:
                raise ValueError(f"API key #{index} in {path} must be at least 16 characters")
            entries[key] = Principal(
                tenant=str(spec.get("tenant", DEFAULT_TENANT)),
                groups=tuple(str(group).lower() for group in spec.get("groups", [])),
                key_id=str(spec.get("name", f"key-{index}")),
                can_write=bool(spec.get("write", False)),
            )
        return cls(entries)

    def resolve(self, key: str | None) -> Principal | None:
        if not key:
            return None
        wanted = _digest(key)
        for digest, principal in self._by_digest.items():
            if hmac.compare_digest(digest, wanted):
                return principal
        return None

    def __len__(self) -> int:
        return len(self._by_digest)


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()
