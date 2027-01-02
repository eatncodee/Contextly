"""Deterministic scoring of one agent reply against a labelled task.

The agent under test is not trusted. Its citations are checked against the
corpus, its answer is read claim by claim, and a fact counts only when it is
stated in a claim that cites the labelled evidence. Declining and being
right are separate checks, reported separately:

- `missed_decline`: an unanswerable part was not declined, or was declined
  and answered anyway;
- `unsupported`: a claim says something its cited passage does not.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from contextly.agent.graph import AgentAnswer
from contextly.agent.tasks import BenchmarkTask, TaskPart, contains
from contextly.domain import Citation, RetrievedChunk
from contextly.evaluation.metrics import covers
from contextly.generation.generator import NO_INFORMATION
from contextly.text import content_tokens, sentences, tokenize

# Raise this whenever a change here can alter a verdict: scores from different versions do not compare.
SCORER_VERSION = 1

NAMED_SHARE = 0.8  # share of a question's content words a decline must name
SUPPORT_SHARE = 0.6  # share of a claim's content words its cited passage must hold
COPY_SHARE = 0.8  # word overlap, both ways, above which a claim is a copy of a passage sentence
ANSWERS_SHARE = 0.34  # share of a declined question's own words that marks a claim as answering it
MAX_PASSAGE_WORDS = 600  # a longer "passage" would let one citation cover a whole page
MAX_ANSWER_WORDS = 300  # per question asked, so that dumping the retrieved text is not an answer

_DECLINE = re.compile(r"(?:\bno\.\s+)?the indexed documents do not contain information about:([^\n]*)", re.IGNORECASE)
_LABEL = re.compile(r"\[[^\[\]|]+\|[^\[\]|]*\|\s*\d+\s*\]")
_MASK = re.compile(r"\x00(\d+)\x00")
_CITED_SPAN = re.compile(r"[^\x00]*(?:\x00\d+\x00[\s,;]*)+")
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_SPACED_UNIT = re.compile(r"(\d)\s+(?=(?:[kmgt]i?b|ms)\b)", re.IGNORECASE)
_NEGATIONS = frozenset({"not", "no", "never", "cannot", "without", "neither", "nor", "none"})


@dataclass(frozen=True)
class Claim:
    text: str
    labels: tuple[str, ...]


@dataclass(frozen=True)
class Verdict:
    evidence_cited: float  # share of labelled evidence covered by a valid citation
    facts_stated: float  # share of labelled facts stated in a claim that cites the evidence
    missed_decline: bool
    false_refusal: bool  # an answerable part was declined
    unsupported: int  # claims their cited passage does not support
    invalid_citations: int  # citations whose passage is not in the corpus page they name
    tool_error: bool
    too_long: bool
    setup_refused: bool  # a declined follow-up earns nothing when the first turn was refused too
    answer_words: int

    @property
    def success(self) -> bool:
        return (
            self.evidence_cited == 1.0
            and self.facts_stated == 1.0
            and not self.missed_decline
            and not self.false_refusal
            and not self.unsupported
            and not self.invalid_citations
            and not self.tool_error
            and not self.too_long
            and not self.setup_refused
        )


class Corpus:
    """Page text by source name, for checking that a cited passage is real."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._pages: dict[str, str] = {}

    def holds(self, citation: Citation) -> bool:
        page = self._page(citation.source)
        if not page or not 0 < len(tokenize(citation.text)) <= MAX_PASSAGE_WORDS:
            return False
        # Chunkers join blocks and drop markup, so each line must be on the page, not the passage as one run.
        lines = [f" {' '.join(words)} " for line in citation.text.splitlines() if (words := tokenize(line))]
        return all(line in page for line in lines)

    def _page(self, source: str) -> str:
        if source not in self._pages:
            path = (self._root / source).resolve()
            text = path.read_text(encoding="utf-8") if path.is_relative_to(self._root) and path.is_file() else ""
            self._pages[source] = f" {' '.join(tokenize(text))} " if text else ""
        return self._pages[source]


def score(task: BenchmarkTask, replies: Sequence[AgentAnswer], corpus: Corpus) -> Verdict:
    """Score the last reply. Earlier replies only have to exist and, before a decline, to answer."""
    reply = replies[-1]
    parts = task.turns[-1].parts
    body, declined = split_declines(reply.answer)
    refused = reply.answer.strip() == NO_INFORMATION and not reply.citations
    claims = [] if refused else read_claims(body, reply.citations)
    valid = {c.label: c for c in reply.citations if corpus.holds(c)}

    wanted = [(part, evidence) for part in parts for evidence in part.evidence]
    cited = sum(any(covers(_as_chunk(c), evidence) for c in valid.values()) for _, evidence in wanted)
    facts = [(part, fact) for part in parts for fact in part.facts]
    stated = sum(_states(part, fact, claims, valid) for part, fact in facts)
    words = sum(len(tokenize(claim.text)) for claim in claims)
    return Verdict(
        evidence_cited=cited / len(wanted) if wanted else 1.0,
        facts_stated=stated / len(facts) if facts else 1.0,
        missed_decline=any(
            not (refused or _names(declined, part, parts)) or _answers(claims, part, parts)
            for part in parts
            if not part.answerable
        ),
        false_refusal=any(part.answerable and (refused or _names(declined, part, parts)) for part in parts),
        unsupported=sum(not is_supported(claim, valid) for claim in claims),
        invalid_citations=sum(not corpus.holds(c) for c in reply.citations),
        tool_error=any(finding["error"] for r in replies for finding in r.findings),
        too_long=words > MAX_ANSWER_WORDS * len(parts),
        setup_refused=task.kind == "follow-up-decline"
        and any(r.answer.strip() == NO_INFORMATION or not r.citations for r in replies[:-1]),
        answer_words=words,
    )


def split_declines(answer: str) -> tuple[str, list[str]]:
    """The answer without its decline lines, and the questions those lines name."""
    named = [piece.strip() for match in _DECLINE.finditer(answer) for piece in match.group(1).split(";")]
    return _DECLINE.sub("\n", answer), [piece for piece in named if piece]


def read_claims(body: str, citations: Sequence[Citation]) -> list[Claim]:
    """Cut the answer into claims, each ending at its citation.

    Known labels are masked first, because a section path can hold sentence
    punctuation or brackets. Text after a sentence's last citation belongs
    to the claim before it.
    """
    labels: list[str] = []
    text = body.replace("\x00", "")

    def mask(label: str) -> str:
        labels.append(label)
        return f"\x00{len(labels) - 1}\x00"

    for label in sorted({c.label for c in citations}, key=len, reverse=True):
        text = text.replace(f"[{label}]", mask(label))
    text = _LABEL.sub(lambda match: mask(match.group(0)[1:-1]), text)

    claims: list[Claim] = []
    for sentence in sentences(text):
        spans = _CITED_SPAN.findall(sentence)
        rest = _CITED_SPAN.sub("", sentence)
        if spans:
            spans[-1] += rest
        else:
            spans = [rest]
        for span in spans:
            words = _BULLET.sub("", _MASK.sub(" ", span)).strip()
            if content_tokens(words):
                claims.append(Claim(words, tuple(labels[int(i)] for i in _MASK.findall(span))))
    return claims


def is_supported(claim: Claim, valid: dict[str, Citation]) -> bool:
    """True when the passages this claim cites say it.

    Its numbers must be there and most of its words must be. A claim that
    copies a passage sentence must also keep that sentence's numbers and
    negations, which catches an edited quote.
    """
    passages = [_join_units(valid[label].text) for label in claim.labels if label in valid]
    if not passages:
        return False
    text = _join_units(claim.text)
    words = set(content_tokens(text))
    held = {token for passage in passages for token in tokenize(passage)}
    if _numbers(text) - held or len(words & held) < SUPPORT_SHARE * len(words):
        return False
    copies = [
        sentence
        for passage in passages
        for sentence in sentences(passage)
        if _is_copy(words, set(content_tokens(sentence)))
    ]
    return not copies or any(
        _numbers(text) == _numbers(sentence) and _polarity(text) == _polarity(sentence)
        for sentence in copies
    )


def _is_copy(claim: set[str], sentence: set[str]) -> bool:
    shared = len(claim & sentence)
    return bool(shared) and shared >= COPY_SHARE * len(claim) and shared >= COPY_SHARE * len(sentence)


def _join_units(text: str) -> str:
    """Write `1 MiB` as `1MiB`, so both spellings are the same word."""
    return _SPACED_UNIT.sub(r"\1", text)


def _numbers(text: str) -> set[str]:
    return {token for token in tokenize(text) if any(char.isdigit() for char in token)}


def _polarity(text: str) -> int:
    expanded = re.sub(r"n['’]t\b", " not", text.lower())
    return sum(token in _NEGATIONS for token in tokenize(expanded)) % 2


def _states(part: TaskPart, fact: Sequence[str], claims: Sequence[Claim], valid: dict[str, Citation]) -> bool:
    """True when a claim holds the fact and cites a passage that covers this part's evidence."""
    proof = {
        label
        for label, citation in valid.items()
        if any(covers(_as_chunk(citation), evidence) for evidence in part.evidence)
    }
    return any(
        proof.intersection(claim.labels) and any(contains(option, claim.text) for option in fact) for claim in claims
    )


def _names(declined: Sequence[str], part: TaskPart, parts: Sequence[TaskPart]) -> bool:
    """True when a declined question is this part and not a similar part of the same message."""
    wanted = set(content_tokens(part.question))
    for piece in declined:
        named = set(content_tokens(piece))
        if not wanted or len(wanted & named) < NAMED_SHARE * len(wanted):
            continue
        rivals = [set(content_tokens(other.question)) for other in parts if other is not part]
        if wanted <= named or all(_jaccard(named, wanted) >= _jaccard(named, rival) for rival in rivals):
            return True
    return False


def _answers(claims: Sequence[Claim], part: TaskPart, parts: Sequence[TaskPart]) -> bool:
    """True when a claim is about this unanswerable part, whatever the decline line says."""
    others = [other for other in parts if other is not part]
    if not others:
        return bool(claims)
    theirs = {word for other in others for word in content_tokens(f"{other.question} {other.answer}")}
    mine = set(content_tokens(part.question)) - theirs
    theirs -= set(content_tokens(part.question))
    for claim in claims:
        words = set(content_tokens(claim.text))
        ours = len(words & mine) / len(mine) if mine else 0.0
        if ours >= ANSWERS_SHARE and ours > (len(words & theirs) / len(theirs) if theirs else 0.0):
            return True
    return False


def _jaccard(left: set[str], right: set[str]) -> float:
    return len(left & right) / len(left | right) if left | right else 0.0


def _as_chunk(citation: Citation) -> RetrievedChunk:
    return RetrievedChunk(citation.chunk_id, citation.text, {"source": citation.source}, citation.score)
