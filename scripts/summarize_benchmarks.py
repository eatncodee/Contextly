"""Pool completed benchmark runs from two separate indexes, one question at a time.

Run from the repository root after bench. The default ledger is Kubernetes.
FastAPI uses --ledger results/fastapi/ledger.json. Never average the rounded
ledger rows: the two sets have different answerable and refusal denominators.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from contextly.bench import ItemResult, summarize
from contextly.evaluation.golden import dataset_fingerprint, load_golden

RESULTS = Path("results")
DATASETS = {"k8s": RESULTS, "fastapi": RESULTS / "fastapi"}


def read_run(dataset: str, directory: Path, profile: str) -> tuple[str, list[ItemResult]]:
    golden = Path("evals") / dataset / "golden.jsonl"
    ledger = json.loads((directory / "ledger.json").read_text(encoding="utf-8"))
    rows = [row for row in ledger if row["profile"] == profile]
    if len(rows) != 1 or rows[0]["dataset_fingerprint"] != dataset_fingerprint(golden):
        raise ValueError(f"{dataset}/{profile}: missing, duplicate or stale ledger row")
    row = rows[0]
    path = directory / "runs" / f"{profile}.json"
    items = [ItemResult(**record) for record in json.loads(path.read_text(encoding="utf-8"))]
    labels = [(i.id, i.answerable, i.category, i.difficulty) for i in load_golden(golden)]
    if [(i.id, i.answerable, i.category, i.difficulty) for i in items] != labels:
        raise ValueError(f"{path}: incomplete or mismatched questions")
    if summarize(items)[0] != row["metrics"]:
        raise ValueError(f"{path}: metrics disagree with the ledger")
    return row["profile_hash"], items


def counts(items: list[ItemResult]) -> dict:
    supported = [i for i in items if i.answerable]
    missing = [i for i in items if not i.answerable]
    return {
        "questions": len(items),
        "answerable": len(supported),
        "hits": sum(bool(i.retrieval.get("hit")) for i in supported),
        "all_evidence_in_candidates": sum(i.candidate_recall == 1 for i in supported),
        "all_evidence_in_top_k": sum(i.retrieval.get("recall") == 1 for i in supported),
        "false_refusals": sum(i.refused and not i.error for i in supported),
        "unanswerable": len(missing),
        "refused": sum(i.refused and not i.error for i in missing),
        "refused_before_generation": sum(
            i.refused and i.guard.startswith("abstained:") and not i.error for i in missing
        ),
        "refused_by_category": dict(Counter(i.category for i in missing if i.refused and not i.error)),
        "stages": dict(Counter(i.stage or "error" for i in items)),
        "multi_hop_stages": dict(Counter(i.stage or "error" for i in items if i.category == "multi-hop")),
        "guard": dict(Counter(i.guard or "none" for i in items)),
    }


def combine(profile: str) -> dict:
    runs = {name: read_run(name, path, profile) for name, path in DATASETS.items()}
    if len({digest for digest, _ in runs.values()}) != 1:
        raise ValueError(f"{profile}: profile settings differ between corpora")
    pooled = [item for _, items in runs.values() for item in items]
    if len({item.id for item in pooled}) != len(pooled):
        raise ValueError("The two corpora have overlapping question IDs")
    return {
        "profile": profile,
        "metrics": summarize(pooled)[0],
        "counts": counts(pooled),
        "by_dataset": {name: counts(items) for name, (_, items) in runs.items()},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profiles", nargs="+", help="Profile names present in both ledgers")
    args = parser.parse_args()
    report = {
        "datasets": {
            name: dataset_fingerprint(Path("evals") / name / "golden.jsonl") for name in DATASETS
        },
        "runs": [combine(name) for name in args.profiles],
    }
    (RESULTS / "combined.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
