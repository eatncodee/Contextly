"""Parent-child hits expand to one parent passage before the answer is written."""

from contextly.domain import RetrievedChunk
from contextly.generation.pipeline import expand_parents


def test_parent_expansion_keeps_one_copy_of_the_parent():
    metadata = {
        "parent_id": "p",
        "parent_text": "short and the rest of the parent.",
        "section_path": "Doc",
        "chunk_index": 0,
        "source": "a.md",
    }
    first = RetrievedChunk(id="1", text="[Doc]\nshort", metadata=metadata, score=1.0)
    second = RetrievedChunk(
        id="2",
        text="[Doc]\nother",
        metadata={**metadata, "chunk_index": 1},
        score=0.5,
    )
    expanded = expand_parents([first, second])
    assert len(expanded) == 1
    assert "rest of the parent" in expanded[0].text
