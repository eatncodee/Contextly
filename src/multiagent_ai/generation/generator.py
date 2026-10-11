"""Grounded answer generation.

The Gemini generator is the production path. The extractive generator is the
offline path: it quotes retrieved sentences and never adds unsupported facts.
"""

from __future__ import annotations

from multiagent_ai.config import Settings
from multiagent_ai.models import RetrievedChunk
from multiagent_ai.textutil import query_coverage, sentences

_SYSTEM = """You answer questions using only the context chunks below.

Rules:
- Use only facts that appear in the chunks.
- Cite each factual claim as [source | section_path | chunk_index].
- If the chunks do not contain the answer, say you do not have that information.
- Do not use outside knowledge for factual claims.
- Keep the answer direct.
"""


class ExtractiveGenerator:
    name = "extractive"

    def generate(self, question: str, chunks: list[RetrievedChunk]) -> str:
        if not chunks:
            return "I do not have that information in the indexed documents."
        ranked: list[tuple[float, str, RetrievedChunk]] = []
        for chunk in chunks:
            for sentence in sentences(_body(chunk.text)):
                coverage = query_coverage(question, sentence)
                if coverage >= 0.34:
                    ranked.append((coverage, sentence, chunk))
        ranked.sort(key=lambda item: item[0], reverse=True)
        if not ranked:
            return "I do not have that information in the indexed documents."
        chosen: list[str] = []
        seen: set[str] = set()
        for _score, sentence, chunk in ranked:
            if sentence in seen:
                continue
            seen.add(sentence)
            chosen.append(_cite(sentence, chunk.citation))
            if len(chosen) == 3:
                break
        return " ".join(chosen)


class GeminiGenerator:
    name = "gemini"

    def __init__(self, settings: Settings) -> None:
        if not settings.gemini_api_key:
            raise ValueError("GEMINI_API_KEY is required for the gemini generator")
        from openai import OpenAI

        self._model = settings.chat_model
        self._client = OpenAI(
            api_key=settings.gemini_api_key,
            base_url=settings.gemini_base_url,
        )

    def generate(self, question: str, chunks: list[RetrievedChunk]) -> str:
        if not chunks:
            return "I do not have that information in the indexed documents."
        context = _format_context(chunks)
        response = self._client.chat.completions.create(
            model=self._model,
            temperature=0.2,
            messages=[
                {"role": "system", "content": _SYSTEM},
                {
                    "role": "user",
                    "content": f"Context:\n{context}\n\nQuestion: {question}",
                },
            ],
        )
        return (response.choices[0].message.content or "").strip()


def build_generator(settings: Settings):
    if settings.gemini_api_key and settings.resolved_embedding_provider() == "gemini":
        return GeminiGenerator(settings)
    if settings.gemini_api_key and settings.embedding_provider == "gemini":
        return GeminiGenerator(settings)
    # A key with the local embedder still prefers Gemini for answers, because
    # generation does not have to share the embedding space.
    if settings.gemini_api_key:
        return GeminiGenerator(settings)
    return ExtractiveGenerator()


def _cite(sentence: str, citation: str) -> str:
    trimmed = sentence.rstrip()
    if trimmed.endswith((".", "!", "?")):
        return f"{trimmed[:-1]} [{citation}]{trimmed[-1]}"
    return f"{trimmed} [{citation}]"


def _body(text: str) -> str:
    if text.startswith("[") and "]\n" in text[:300]:
        return text.split("]\n", 1)[1]
    return text


def _format_context(chunks: list[RetrievedChunk]) -> str:
    blocks: list[str] = []
    for chunk in chunks:
        blocks.append(f"[{chunk.citation}]\n{chunk.text}")
    return "\n\n".join(blocks)
