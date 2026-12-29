"""Run the offline scale CLI against a tiny, disposable corpus."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_latency.py"


@pytest.mark.skipif(sys.platform != "linux", reason="The harness measures Linux peak RSS")
def test_scale_measures_only_timed_queries_at_each_size(tmp_path: Path):
    corpus = tmp_path / "evals/k8s/corpus"
    corpus.mkdir(parents=True)
    (corpus / "sample.md").write_text("Pods use containers. " * 60, encoding="utf-8")
    questions = [{"id": str(i), "question": f"What does Pod {i} use?", "answerable": True} for i in range(6)]
    (corpus.parent / "golden.jsonl").write_text(
        "\n".join(json.dumps(item) for item in questions), encoding="utf-8"
    )
    out = tmp_path / "result.json"
    subprocess.run(
        [sys.executable, str(SCRIPT), "--scale", "40", "53", "--out", str(out)],
        cwd=tmp_path,
        check=True,
        timeout=60,
    )
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["embedder"] == "local-hash"
    assert [row["documents"] for row in report["checkpoints"]] == [40, 53]
    for row in report["checkpoints"]:
        assert row["documents_per_second"] == pytest.approx(
            row["documents"] / row["build_seconds"], rel=0.001
        )
        assert {(r["retriever"], r["clients"]) for r in row["runs"]} == {
            ("dense", 1),
            ("dense", 4),
            ("hybrid", 1),
            ("hybrid", 4),
        }
        for run in row["runs"]:
            samples = sorted(run["samples_ms"]["elapsed"])
            assert len(samples) == run["queries"] == len(questions)
            assert run["latency_ms"]["elapsed"] == {"p50": samples[2], "p95": samples[-1], "p99": samples[-1]}
            assert run["queries_per_second"] == pytest.approx(len(samples) / run["seconds"], rel=0.001)
    assert not list(tmp_path.glob("contextly-latency-*"))
