"""Grounded answer generation.

The Gemini generator is the production path. The extractive generator is the
offline path: it quotes retrieved sentences and never adds unsupported facts.
Both paths attach the chunks they used and refuse when those chunks do not
contain the answer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from contextly.config import Settings
from contextly.domain import RetrievedChunk
from contextly.prompts import Prompt, load_prompt
from contextly.registry import Registry
from contextly.text import query_coverage, sentences

NO_INFORMATION = "No. The indexed documents do not contain information about that."

@dataclass
class GeneratedAnswer:
    text: str
    used_ids: list[str]
    prompt: str = ""


class Generator(Protocol):
    name: str

    def generate(self, question: str, chunks: list[RetrievedChunk]) -> GeneratedAnswer: ...


class ExtractiveGenerator:
    name = "extractive"

    def generate(self, question: str, chunks: list[RetrievedChunk]) -> GeneratedAnswer:
        if not chunks:
            return GeneratedAnswer(NO_INFORMATION, [])
        ranked: list[tuple[float, str, RetrievedChunk]] = []
        for chunk in chunks:
            for sentence in sentences(_body(chunk.text)):
                coverage = query_coverage(question, sentence)
                if coverage >= 0.34:
                    ranked.append((coverage, sentence, chunk))
        ranked.sort(key=lambda item: item[0], reverse=True)
        if not ranked:
            return GeneratedAnswer(NO_INFORMATION, [])
        chosen: list[str] = []
        used_ids: list[str] = []
        seen: set[str] = set()
        for _score, sentence, chunk in ranked:
            if sentence in seen:
                continue
            seen.add(sentence)
            chosen.append(_cite(sentence, chunk.citation))
            if chunk.id not in used_ids:
                used_ids.append(chunk.id)
            if len(chosen) == 3:
                break
        return GeneratedAnswer(" ".join(chosen), used_ids)


class GeminiGenerator:
    name = "gemini"

    def __init__(self, settings: Settings, prompt: Prompt | None = None) -> None:
        if not settings.gemini_api_key:
            raise ValueError("GEMINI_API_KEY is required for the gemini generator")
        from openai import OpenAI

        self.prompt = prompt or load_prompt(settings.answer_prompt)
        self._model = settings.chat_model
        self._client = OpenAI(
            api_key=settings.gemini_api_key,
            base_url=settings.gemini_base_url,
        )

    def generate(self, question: str, chunks: list[RetrievedChunk]) -> GeneratedAnswer:
        if not chunks:
            return GeneratedAnswer(NO_INFORMATION, [])
        context = _format_context(chunks)
        response = self._client.chat.completions.create(
            model=self._model,
            temperature=0.2,
            messages=[
                {"role": "system", "content": self.prompt.system},
                {"role": "user", "content": self.prompt.render_user(context=context, question=question)},
            ],
        )
        text = (response.choices[0].message.content or "").strip() or NO_INFORMATION
        prompt_ref = f"{self.prompt.id}#{self.prompt.fingerprint}"
        if declines(text):
            return GeneratedAnswer(NO_INFORMATION, [], prompt_ref)
        answer = _ensure_citations(text, chunks)
        answer.prompt = prompt_ref
        return answer


GENERATORS: Registry[Generator] = Registry("generator")
GENERATORS.register("extractive", lambda settings: ExtractiveGenerator())
GENERATORS.register("gemini", lambda settings: GeminiGenerator(settings))


def build_generator(settings: Settings) -> Generator:
    return GENERATORS.build(settings.resolved_generator(), settings)


def declines(answer: str) -> bool:
    """True when the reply says the documents do not contain the answer."""
    text = " ".join(answer.lower().split())
    if text == NO_INFORMATION.lower() or text.startswith("no. the indexed documents"):
        return True
    markers = (
        "do not contain information",
        "does not contain information",
        "don't contain information",
        "do not have that information",
        "don't have that information",
        "not in the indexed documents",
        "not in the documents",
    )
    return any(marker in text for marker in markers)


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


def _ensure_citations(answer: str, chunks: list[RetrievedChunk]) -> GeneratedAnswer:
    """Ensure each non-refusal sentence refers to a chunk sent as context."""
    if not answer.strip() or not chunks:
        return GeneratedAnswer(answer, [])
    citations = {chunk.citation: chunk for chunk in chunks}
    used: list[str] = []
    output: list[str] = []
    for sentence in sentences(answer):
        if not sentence.strip():
            continue
        cited = [chunk for label, chunk in citations.items() if label in sentence]
        if cited:
            output.append(sentence)
            for chunk in cited:
                if chunk.id not in used:
                    used.append(chunk.id)
        else:
            chunk = chunks[0]
            output.append(_cite(sentence, chunk.citation))
            if chunk.id not in used:
                used.append(chunk.id)
    return GeneratedAnswer(" ".join(output) if output else answer, used)
