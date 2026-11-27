"""Build the Kubernetes evaluation corpus from a kubernetes/website checkout.

    git clone --depth 1 --filter=blob:none --sparse https://github.com/kubernetes/website.git site
    git -C site sparse-checkout set content/en/docs/concepts
    uv run python scripts/build_k8s_corpus.py site datasets/k8s/corpus

Selects every concept page between 3 KB and 40 KB (skipping `_index.md`
stubs) and rewrites Hugo shortcodes into plain Markdown. The output is
deterministic for a given commit, which is recorded in `SOURCE.md`.
"""

from __future__ import annotations

import argparse
import re
import subprocess
from pathlib import Path

MIN_BYTES = 3_000
MAX_BYTES = 40_000

_FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_TOOLTIP = re.compile(r"\{\{<\s*glossary_tooltip([^>]*)>\}\}")
_FEATURE = re.compile(r"\{\{<\s*feature-state([^>]*)>\}\}")
_CALLOUT_OPEN = re.compile(r"\{\{[<%]\s*(note|caution|warning)\s*[>%]\}\}")
_HEADING = re.compile(r"\{\{%\s*heading\s+\"([^\"]+)\"\s*%\}\}")
_CODE_SAMPLE = re.compile(r"\{\{%\s*code_sample([^%]*)%\}\}")
_ANY_SHORTCODE = re.compile(r"\{\{[<%].*?[>%]\}\}", re.DOTALL)
_LINK = re.compile(r"(?<!!)\[([^\]]+)\]\([^)]+\)")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_ATTR = re.compile(r'(\w+)="([^"]*)"')
_HEADINGS = {"whatsnext": "What's next", "prerequisites": "Before you begin", "objectives": "Objectives"}


def clean(raw: str) -> tuple[str, str]:
    title = ""
    match = _FRONT_MATTER.match(raw)
    body = raw
    if match:
        for line in match.group(1).splitlines():
            if line.startswith("title:"):
                title = line.split(":", 1)[1].strip().strip('"').strip("'")
        body = raw[match.end() :]
    body = _COMMENT.sub("", body)
    body = _TOOLTIP.sub(_tooltip, body)
    body = _FEATURE.sub(_feature, body)
    body = _CALLOUT_OPEN.sub(lambda m: f"**{m.group(1).capitalize()}:**", body)
    body = _HEADING.sub(lambda m: _HEADINGS.get(m.group(1), m.group(1)), body)
    body = _CODE_SAMPLE.sub(_code_sample, body)
    body = _ANY_SHORTCODE.sub("", body)
    body = _IMAGE.sub("", body)
    body = _LINK.sub(r"\1", body)
    body = re.sub(r"[ \t]+\n", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return title, f"# {title}\n\n{body}\n" if title else f"{body}\n"


def _attrs(raw: str) -> dict[str, str]:
    return dict(_ATTR.findall(raw))


def _tooltip(match: re.Match[str]) -> str:
    attrs = _attrs(match.group(1))
    return attrs.get("text") or attrs.get("term_id", "").replace("-", " ")


def _feature(match: re.Match[str]) -> str:
    attrs = _attrs(match.group(1))
    version = attrs.get("for_k8s_version", "")
    state = attrs.get("state", "")
    return f"*Feature state: Kubernetes {version} [{state}]*" if version or state else ""


def _code_sample(match: re.Match[str]) -> str:
    name = _attrs(match.group(1)).get("file", "")
    return f"(Example manifest: `{name}`)" if name else ""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("site", type=Path, help="kubernetes/website checkout")
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    concepts = args.site / "content/en/docs/concepts"
    commit = subprocess.run(
        ["git", "-C", str(args.site), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    pages = sorted(
        path
        for path in concepts.rglob("*.md")
        if path.name != "_index.md" and MIN_BYTES <= path.stat().st_size <= MAX_BYTES
    )
    args.out.mkdir(parents=True, exist_ok=True)
    written = 0
    for page in pages:
        _title, text = clean(page.read_text(encoding="utf-8"))
        target = args.out / page.relative_to(concepts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        written += 1
    print(f"{written} pages from kubernetes/website@{commit}")


if __name__ == "__main__":
    main()
