"""Write an `contextly eval` dataset from the answerable golden items.

RAGAS needs a reference answer, so unanswerable items are left out. Items
are taken at an even stride so every category is represented.

    uv run python scripts/golden_to_eval_set.py evals/k8s/golden.jsonl 40 > evals/k8s/ragas_sample.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from contextly.evaluation.golden import load_golden


def main(golden: Path, count: int) -> None:
    answerable = [item for item in load_golden(golden) if item.answerable and item.answer]
    stride = max(1, len(answerable) // count)
    picked = answerable[::stride][:count]
    rows = [
        {"id": item.id, "question": item.question, "ground_truth": item.answer, **item.filters}
        for item in picked
    ]
    json.dump(rows, sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]), int(sys.argv[2]))
