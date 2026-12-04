"""Citations must name a retrieved chunk; uncited claims are reported, never patched."""

from contextly.domain import RetrievedChunk
from contextly.generation.guard import check_citations


def _chunk(chunk_id: str, source: str, index: int) -> RetrievedChunk:
    return RetrievedChunk(
        id=chunk_id,
        text="body",
        metadata={"source": source, "section_path": "Pods > Lifecycle", "chunk_index": index},
        score=0.9,
    )


CHUNKS = [_chunk("a", "pods.md", 3), _chunk("b", "jobs.md", 0)]


def test_valid_citations_resolve_even_when_the_section_text_drifts():
    check = check_citations("Pods restart on failure [pods.md | Pods | 3].", CHUNKS)
    assert check.ok
    assert check.used_ids == ["a"]
    assert "[pods.md | Pods > Lifecycle | 3]" in check.text


def test_invented_citation_is_removed_and_reported():
    check = check_citations("Jobs retry six times [jobs.md | Jobs | 99].", CHUNKS)
    assert not check.ok
    assert check.invalid == ["[jobs.md | Jobs | 99]"]
    assert "99" not in check.text
    assert check.uncited == ["Jobs retry six times."]


def test_uncited_sentence_is_reported_not_patched():
    check = check_citations("Pods restart [pods.md | Pods | 3]. They also fly.", CHUNKS)
    assert check.used_ids == ["a"]
    assert check.uncited == ["They also fly."]
    assert "They also fly." in check.text


def test_a_heading_with_sentence_punctuation_does_not_split_its_citation():
    chunk = RetrievedChunk(
        id="i",
        text="body",
        metadata={"source": "ingress.md", "section_path": "Ingress > What is Ingress? 1. Routing", "chunk_index": 2},
        score=0.9,
    )
    check = check_citations("Ingress exposes HTTP routes [ingress.md | Ingress > What is Ingress? | 2].", [chunk])
    assert check.ok, check.uncited


def test_an_uncited_sentence_is_still_reported_next_to_a_cited_one():
    check = check_citations("Pods restart on failure [pods.md | Pods | 3]. Jobs never retry.", CHUNKS)
    assert check.uncited == ["Jobs never retry."]


def test_nul_characters_in_the_answer_cannot_fake_a_citation():
    check = check_citations("Pods die. \x000\x00 Jobs retry [jobs.md | Jobs | 0].", CHUNKS)
    assert check.uncited == ["Pods die."]
    assert "\x00" not in check.text
