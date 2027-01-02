"""Autopilot: search pipeline configurations on a dev split, verify on a held-out test split.

Successive halving: every configuration answers a small stratified slice of
the dev split; the best third advance to a slice three times larger, until
the finalists answer the whole dev split. Configurations that share an index
(embedder + chunking) share one sandboxed index, one BM25 index, and one
cross-encoder, so a search over many configurations costs a handful of
index builds. The winner is then scored once on test items no stage of the
search ever saw, so the report carries a generalization gap rather than a
tuned-on-the-test number. Finalists also yield a quality/latency Pareto
frontier, because the best configuration is not always the one to ship.
"""

from __future__ import annotations

import copy
import itertools
import math
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from contextly.app import ProductionRAG
from contextly.bench import index_key, score_item, summarize
from contextly.config import Settings
from contextly.evaluation.golden import GoldenItem, stable_split
from contextly.generation.reranker import Reranker, build_reranker
from contextly.retrieval.base import RETRIEVERS, Retriever
from contextly.sandbox import DEFAULT_ROOT, sandbox

DEFAULT_SPACE: dict[str, list[object]] = {
    "retriever": ["dense", "hybrid", "bm25"],
    "reranker": ["none", "hybrid", "cross-encoder"],
    "candidate_k": [20, 40],
    "top_k": [3, 5, 8],
    "chunking": [("section", 800, 120), ("recursive", 800, 120), ("section", 500, 80)],
}


@dataclass
class Trial:
    config: dict[str, object]
    rung: int
    items: int
    metrics: dict[str, float]

    @property
    def quality(self) -> float:
        return float(self.metrics.get("quality", 0.0))


@dataclass
class SearchResult:
    space: dict[str, list[object]]
    dev_size: int
    test_size: int
    trials: list[Trial] = field(default_factory=list)
    pareto: list[Trial] = field(default_factory=list)
    pareto_rung0: list[Trial] = field(default_factory=list)
    winner: Trial | None = None
    test_metrics: dict[str, float] = field(default_factory=dict)

    @property
    def generalization_gap(self) -> float:
        if self.winner is None or not self.test_metrics:
            return 0.0
        return round(self.winner.quality - float(self.test_metrics.get("quality", 0.0)), 4)


def split(items: Sequence[GoldenItem], test_fraction: float = 0.25) -> tuple[list[GoldenItem], list[GoldenItem]]:
    """The same stable stratified split `calibrate` uses."""
    return stable_split(list(items), test_fraction)


def configurations(space: Mapping[str, Sequence[object]]) -> list[dict[str, object]]:
    keys = list(space)
    return [dict(zip(keys, values, strict=True)) for values in itertools.product(*(space[key] for key in keys))]


def rung_sizes(configs: int, dev: int, eta: int = 3) -> list[tuple[int, int]]:
    """(configs kept, items scored) per rung, ending with the full dev split."""
    rungs = max(1, math.ceil(math.log(max(configs, 1), eta)))
    sizes: list[tuple[int, int]] = []
    kept = configs
    for rung in range(rungs):
        items = dev if rung == rungs - 1 else max(8, math.ceil(dev / eta ** (rungs - 1 - rung)))
        sizes.append((kept, min(items, dev)))
        kept = max(1, math.ceil(kept / eta))
    return sizes


def optimize(
    base: Settings,
    corpus: Path,
    items: Sequence[GoldenItem],
    space: Mapping[str, Sequence[object]] = DEFAULT_SPACE,
    eta: int = 3,
    test_fraction: float = 0.25,
    sandbox_root: Path = DEFAULT_ROOT,
    progress: Callable[[str], None] | None = None,
) -> SearchResult:
    dev, test = split(items, test_fraction)
    configs = configurations(space)
    result = SearchResult(space={k: list(v) for k, v in space.items()}, dev_size=len(dev), test_size=len(test))
    say = progress or (lambda message: None)
    with ExitStack() as stack:
        variants = _Variants(base, corpus, stack, sandbox_root, say)
        alive = configs
        ordered = interleave_strata(dev)
        for rung, (_, size) in enumerate(rung_sizes(len(configs), len(dev), eta)):
            subset = ordered[:size]
            trials = [_trial(variants.rag(config), config, rung, subset) for config in alive]
            result.trials.extend(trials)
            trials.sort(key=lambda trial: trial.quality, reverse=True)
            say(f"rung {rung}: {len(alive)} configs on {size} dev items, best {trials[0].quality:.3f}")
            final = trials
            alive = [trial.config for trial in trials[: max(1, math.ceil(len(trials) / eta))]]
        result.pareto = pareto(final)
        result.pareto_rung0 = pareto([trial for trial in result.trials if trial.rung == 0])
        result.winner = final[0]
        test_items = [score_item(variants.rag(result.winner.config), item) for item in test]
        result.test_metrics, _ = summarize(test_items)
        say(f"winner dev {result.winner.quality:.3f}, test {result.test_metrics['quality']:.3f}")
    return result


def interleave_strata(items: Sequence[GoldenItem]) -> list[GoldenItem]:
    """Round-robin across (answerable, category) strata so every prefix keeps the mix.

    Successive-halving rungs score prefixes of the dev split; without this a
    small early rung could hold no unanswerable item at all.
    """
    strata: dict[tuple[bool, str], list[GoldenItem]] = defaultdict(list)
    for item in items:
        strata[(item.answerable, item.category)].append(item)
    queues = [list(group) for _, group in sorted(strata.items())]
    ordered: list[GoldenItem] = []
    while any(queues):
        for queue in queues:
            if queue:
                ordered.append(queue.pop(0))
    return ordered


def pareto(trials: Sequence[Trial]) -> list[Trial]:
    """Trials no other trial beats on both quality (higher) and p50 latency (lower)."""
    front: list[Trial] = []
    for trial in trials:
        latency = trial.metrics.get("latency_p50_ms", 0.0)
        dominated = any(
            other.quality >= trial.quality
            and other.metrics.get("latency_p50_ms", 0.0) <= latency
            and (other.quality > trial.quality or other.metrics.get("latency_p50_ms", 0.0) < latency)
            for other in trials
        )
        if not dominated:
            front.append(trial)
    return sorted(front, key=lambda trial: trial.metrics.get("latency_p50_ms", 0.0))


def to_settings(base: Settings, config: Mapping[str, object]) -> Settings:
    values: dict[str, Any] = dict(config)
    chunking = values.pop("chunking", None)
    if chunking is not None:
        chunker, size, overlap = chunking
        values.update(chunker=chunker, chunk_size=size, chunk_overlap=overlap)
    return replace(base, **values)


def profile_toml(settings: Settings, name: str, note: str) -> str:
    keys = ("embedding_provider", "local_embedding_model", "chunker", "chunk_size", "chunk_overlap",
            "parent_chunk_size", "child_chunk_size", "child_chunk_overlap", "semantic_breakpoint_percentile",
            "retriever", "rrf_k", "query_rewrite", "reranker", "cross_encoder_model", "rerank_semantic_weight",
            "rerank_bm25_weight", "rerank_section_weight", "mmr_lambda", "candidate_k", "top_k", "generator",
            "answer_prompt", "abstention", "abstain_threshold")
    lines = [f'name = "{name}"', f'description = "{note}"', ""]
    for key in keys:
        value = getattr(settings, key)
        lines.append(f'{key} = "{value}"' if isinstance(value, str) else f"{key} = {value}")
    return "\n".join(lines) + "\n"


class _Variants:
    """Builds a ProductionRAG per configuration, sharing indexes, BM25 postings, and models."""

    def __init__(self, base: Settings, corpus: Path, stack: ExitStack, root: Path, say: Callable[[str], None]) -> None:
        self.base = base
        self.corpus = corpus
        self.stack = stack
        self.root = root
        self.say = say
        self._indexes: dict[tuple[object, ...], ProductionRAG] = {}
        self._retrievers: dict[tuple[tuple[object, ...], str], Retriever] = {}
        self._rerankers: dict[str, Reranker] = {}

    def rag(self, config: Mapping[str, object]) -> ProductionRAG:
        settings = to_settings(self.base, config)
        key = index_key(settings)
        owner = self._indexes.get(key)
        if owner is None:
            box = self.stack.enter_context(sandbox(root=self.root))
            owner = ProductionRAG(box.settings(settings))
            report = owner.ingest(self.corpus).whole()
            self.say(f"indexed {report.chunks_written} chunks for {settings.chunker}/{settings.chunk_size}")
            self._indexes[key] = owner
        variant = copy.copy(owner)
        stage: dict[str, Any] = {k: getattr(settings, k) for k in ("retriever", "reranker", "candidate_k", "top_k")}
        variant.settings = replace(owner.settings, **stage)
        variant.retriever = self._retriever(key, owner, settings.retriever)
        variant.reranker = self._reranker(settings)
        return variant

    def _retriever(self, key: tuple[object, ...], owner: ProductionRAG, name: str) -> Retriever:
        """One retriever per (index, name), built through the registry like the app does."""
        if (key, name) not in self._retrievers:
            self._retrievers[(key, name)] = RETRIEVERS.build(name, replace(owner.settings, retriever=name), owner.store)
        return self._retrievers[(key, name)]

    def _reranker(self, settings: Settings) -> Reranker:
        if settings.reranker not in self._rerankers:
            self._rerankers[settings.reranker] = build_reranker(settings)
        return self._rerankers[settings.reranker]


def _trial(rag: ProductionRAG, config: dict[str, object], rung: int, subset: Sequence[GoldenItem]) -> Trial:
    summary, _ = summarize([score_item(rag, item) for item in subset])
    return Trial(config=config, rung=rung, items=len(subset), metrics=summary)
