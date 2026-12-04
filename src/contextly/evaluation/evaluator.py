"""Score a RAG answer without requiring a judge model.

Faithfulness checks that answer sentences are supported by the retrieved
context. Answer relevance compares the question and the answer in the same
embedding space used at retrieval time. Context precision asks whether the
retrieved chunks are about the question. Context recall asks whether the
ground-truth answer is covered by those chunks.
"""

from __future__ import annotations

import json
import math
from typing import Any

from contextly.config import Settings
from contextly.domain import EvalReport, EvalSample
from contextly.indexing.embeddings import Embedder
from contextly.text import cosine, sentences, token_overlap


class HeuristicEvaluator:
    def __init__(
        self,
        embedder: Embedder,
        support_cosine: float = 0.45,
        support_overlap: float = 0.34,
        precision_cosine: float = 0.35,
    ) -> None:
        self.embedder = embedder
        self.support_cosine = support_cosine
        self.support_overlap = support_overlap
        self.precision_cosine = precision_cosine

    def evaluate(self, sample: EvalSample) -> EvalReport:
        notes: list[str] = []
        faithfulness = self._faithfulness(sample.answer, sample.contexts)
        answer_relevance = self._similarity(sample.question, sample.answer)
        context_precision = self._context_precision(sample.question, sample.contexts)
        context_recall = None
        if sample.ground_truth:
            context_recall = self._coverage(sample.ground_truth, sample.contexts)
        hit_rate = _hit_rate(sample)
        parts = [faithfulness, answer_relevance, context_precision]
        if context_recall is not None:
            parts.append(context_recall)
        if hit_rate is not None:
            parts.append(hit_rate)
        else:
            notes.append("No retrieval expectation was provided.")
        if context_recall is None:
            notes.append("No ground truth was provided.")
        composite = sum(parts) / len(parts) if parts else 0.0
        return EvalReport(
            faithfulness=faithfulness,
            answer_relevance=answer_relevance,
            context_precision=context_precision,
            context_recall=context_recall,
            retrieval_hit_rate=hit_rate,
            composite=composite,
            notes=notes,
        )

    def _faithfulness(self, answer: str, contexts: list[str]) -> float:
        claims = [sentence for sentence in sentences(answer) if sentence]
        if not claims:
            return 0.0
        if not contexts:
            return 0.0
        supported = sum(1 for claim in claims if self._is_supported(claim, contexts))
        return supported / len(claims)

    def _coverage(self, reference: str, contexts: list[str]) -> float:
        claims = [sentence for sentence in sentences(reference) if sentence]
        if not claims:
            return 0.0
        if not contexts:
            return 0.0
        supported = sum(1 for claim in claims if self._is_supported(claim, contexts))
        return supported / len(claims)

    def _is_supported(self, claim: str, contexts: list[str]) -> bool:
        claim_vector = self.embedder.embed_query(claim)
        for context in contexts:
            if token_overlap(claim, context) >= self.support_overlap:
                return True
            if cosine(claim_vector, self.embedder.embed_query(context)) >= self.support_cosine:
                return True
        return False

    def _similarity(self, left: str, right: str) -> float:
        score = cosine(self.embedder.embed_query(left), self.embedder.embed_query(right))
        return max(0.0, min(1.0, score))

    def _context_precision(self, question: str, contexts: list[str]) -> float:
        if not contexts:
            return 0.0
        query_vector = self.embedder.embed_query(question)
        relevant = 0
        for context in contexts:
            similarity = cosine(query_vector, self.embedder.embed_query(context))
            if similarity >= self.precision_cosine or token_overlap(question, context) >= 0.15:
                relevant += 1
        return relevant / len(contexts)


class LLMJudgeEvaluator:
    """Ask the chat model for the same rubric. The model must return JSON."""

    def __init__(self, complete) -> None:
        self._complete = complete

    def evaluate(self, sample: EvalSample) -> EvalReport:
        prompt = (
            "Score this RAG result. Return JSON with keys faithfulness, "
            "answer_relevance, context_precision, context_recall. Each value "
            "is a number from 0 to 1. Use null for context_recall when no "
            "ground truth is given.\n\n"
            f"Question: {sample.question}\n"
            f"Answer: {sample.answer}\n"
            f"Contexts: {sample.contexts}\n"
            f"Ground truth: {sample.ground_truth}\n"
        )
        raw = self._complete(prompt)
        payload = json.loads(_extract_json(raw))
        faithfulness = float(payload["faithfulness"])
        answer_relevance = float(payload["answer_relevance"])
        context_precision = float(payload["context_precision"])
        recall_raw = payload.get("context_recall")
        context_recall = None if recall_raw is None else float(recall_raw)
        parts = [faithfulness, answer_relevance, context_precision]
        if context_recall is not None:
            parts.append(context_recall)
        return EvalReport(
            faithfulness=faithfulness,
            answer_relevance=answer_relevance,
            context_precision=context_precision,
            context_recall=context_recall,
            retrieval_hit_rate=_hit_rate(sample),
            composite=sum(parts) / len(parts),
            notes=["Scores came from the LLM judge."],
        )


class RagasEvaluator:
    """Optional Ragas-backed evaluation judged by the configured Gemini chat model.

    Ragas defaults to OpenAI for both the judge and the embeddings, so both
    are passed explicitly: Gemini through its OpenAI-compatible endpoint, and
    this project's own embedder for answer relevancy.
    """

    def __init__(self, embedder: Embedder, settings: Settings | None = None) -> None:
        self.embedder = embedder
        self.settings = settings

    def evaluate(self, sample: EvalSample) -> EvalReport:
        if not sample.ground_truth:
            raise ValueError("Ragas evaluation requires ground_truth for context precision and recall")
        try:
            from datasets import Dataset
            from ragas import evaluate
            from ragas.metrics import (
                answer_relevancy,
                context_precision,
                context_recall,
                faithfulness,
            )
        except ImportError as exc:
            raise RuntimeError(
                "Ragas evaluation requires the optional dependencies: uv sync --extra ragas"
            ) from exc
        if self.settings is None or not self.settings.gemini_api_key:
            raise RuntimeError("Ragas evaluation needs GEMINI_API_KEY for its judge model")
        llm, embeddings = _ragas_models(self.settings, self.embedder)

        row = {
            "question": [sample.question],
            "answer": [sample.answer],
            "contexts": [sample.contexts],
        }
        metrics = [faithfulness, answer_relevancy, context_precision]
        row["ground_truth"] = [sample.ground_truth]
        metrics.append(context_recall)
        result: Any = evaluate(
            Dataset.from_dict(row), metrics=metrics, llm=llm, embeddings=embeddings, show_progress=False
        )
        scores = result.to_pandas().iloc[0].to_dict()
        faith = _score(scores, "faithfulness")
        relevance = _score(scores, "answer_relevancy")
        precision = _score(scores, "context_precision")
        recall = _score(scores, "context_recall")
        hit_rate = _hit_rate(sample)
        parts = [faith, relevance, precision]
        parts.append(recall)
        if hit_rate is not None:
            parts.append(hit_rate)
        return EvalReport(
            faithfulness=faith,
            answer_relevance=relevance,
            context_precision=precision,
            context_recall=recall,
            retrieval_hit_rate=hit_rate,
            composite=sum(parts) / len(parts),
            notes=["Scores from Ragas; retrieval hit rate is computed by this project."],
        )


def _ragas_models(settings: Settings, embedder: Embedder) -> tuple[Any, Any]:
    import httpx
    from langchain_core.embeddings import Embeddings
    from langchain_openai import ChatOpenAI
    from pydantic import SecretStr
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.llms import LangchainLLMWrapper

    class _ProjectEmbeddings(Embeddings):
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return embedder.embed_documents(texts)

        def embed_query(self, text: str) -> list[float]:
            return embedder.embed_query(text)

    # langchain_openai caches one async HTTP client per process, bound to the
    # first event loop; ragas runs each evaluate() in a new loop, so a cached
    # client fails with "Event loop is closed". Give each judge its own.
    chat = ChatOpenAI(
        http_async_client=httpx.AsyncClient(timeout=120),
        model=settings.chat_model,
        base_url=settings.gemini_base_url,
        api_key=SecretStr(settings.gemini_api_key or ""),
        temperature=0,
    )
    return LangchainLLMWrapper(chat), LangchainEmbeddingsWrapper(_ProjectEmbeddings())


def _hit_rate(sample: EvalSample) -> float | None:
    if sample.relevant_chunk_ids:
        found = set(sample.retrieved_chunk_ids) & set(sample.relevant_chunk_ids)
        return 1.0 if found else 0.0
    if sample.relevant_section:
        needle = sample.relevant_section.lower()
        for section in sample.retrieved_sections:
            if needle in section.lower():
                return 1.0
        return 0.0
    return None


def _extract_json(raw: str) -> str:
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("LLM judge did not return JSON")
    return raw[start : end + 1]


def _score(scores: dict, key: str) -> float:
    value = scores.get(key)
    if value is None:
        raise ValueError(f"Ragas did not return the required {key} score")
    number = float(value)
    # Ragas reports a failed metric as NaN; clamping NaN with min/max yields 1.0.
    if math.isnan(number):
        raise ValueError(f"Ragas failed to compute {key}")
    return max(0.0, min(1.0, number))
