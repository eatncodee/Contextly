"""Build the English FastAPI tutorial and advanced guide corpus from a checkout."""

from __future__ import annotations

import argparse
import re
from pathlib import Path


def clean(raw: str) -> str:
    # These includes reference source files outside the documentation snapshot.
    text = re.sub(r"(?m)^\s*\{(?:\* .*?\*|!.*?!)\}\s*$", "\n", raw)
    text = re.sub(r'<img\b[^>]*>|<div class="screenshot">|</div>', "", text)
    text = re.sub(r"(?m)^///.*$", "", text)
    text = re.sub(r"(?m) +\{ #[^}]+\} *$", "", text)
    text = re.sub(r"!?\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"(?m)[ \t]+$", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    root = args.checkout / "docs/en/docs"
    for section in ("tutorial", "advanced"):
        for page in sorted((root / section).rglob("*.md")):
            if page.name == "index.md" or not 2750 <= page.stat().st_size <= 40000:
                continue
            target = args.out / page.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(clean(page.read_text(encoding="utf-8")), encoding="utf-8")


if __name__ == "__main__":
    main()
