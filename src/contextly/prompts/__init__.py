"""Versioned prompts.

Each prompt is a TOML file at `prompts/<name>/<version>.toml`, addressed as
`name@version`. A bare `name` resolves to the highest version. The
fingerprint is a hash of the prompt text, recorded with each answer so a log
line can be traced to the exact text that produced it.
"""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from functools import cache
from importlib import resources


class UnknownPrompt(ValueError):
    pass


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    system: str
    user: str
    description: str = ""
    retry: str = ""
    context_format: str = "plain"

    @property
    def id(self) -> str:
        return f"{self.name}@{self.version}"

    @property
    def fingerprint(self) -> str:
        digest = hashlib.sha256(f"{self.system}\x00{self.user}\x00{self.retry}".encode()).hexdigest()
        return digest[:12]

    def render_user(self, **values: str) -> str:
        return self.user.format(**values)


@cache
def load_prompt(ref: str) -> Prompt:
    name, _, version = ref.strip().partition("@")
    versions = available_versions(name)
    if not versions:
        raise UnknownPrompt(f"No prompt named '{name}'. Known: {', '.join(prompt_names())}")
    if not version:
        version = versions[-1]
    if version not in versions:
        raise UnknownPrompt(f"Prompt '{name}' has no version '{version}'. Known: {', '.join(versions)}")
    raw = tomllib.loads(_root().joinpath(name, f"{version}.toml").read_text(encoding="utf-8"))
    return Prompt(
        name=name,
        version=version,
        system=str(raw["system"]),
        user=str(raw.get("user", "{question}")),
        description=str(raw.get("description", "")),
        retry=str(raw.get("retry", "")),
        context_format=str(raw.get("context_format", "plain")),
    )


def prompt_names() -> list[str]:
    return sorted(item.name for item in _root().iterdir() if item.is_dir() and not item.name.startswith("_"))


def available_versions(name: str) -> list[str]:
    folder = _root().joinpath(name)
    if not folder.is_dir():
        return []
    stems = [item.name.removesuffix(".toml") for item in folder.iterdir() if item.name.endswith(".toml")]
    return sorted(stems, key=_version_key)


def _version_key(version: str) -> tuple[int, str]:
    digits = version.lstrip("v")
    return (int(digits), version) if digits.isdigit() else (-1, version)


def _root():
    return resources.files(__package__)
