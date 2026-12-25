"""The section chunker does not let one heading's text into another chunk."""

import pytest

from contextly.config import Settings
from contextly.domain import LoadedDocument, Page
from contextly.ingestion.chunker import chunk_document
from contextly.ingestion.loaders import load_bytes
from contextly.ingestion.strategies import SectionAwareChunker, build_chunker, chunker_names

HANDBOOK = """# Company Handbook

## Refund Policy

Customers may request a refund within 30 days of purchase. Refunds are issued to the original payment method.

## Remote Work

Employees may work remotely up to three days per week. Core hours are 10:00 to 16:00.
"""


def _doc(text: str, file_type: str = "md", pages: list[Page] | None = None) -> LoadedDocument:
    return LoadedDocument(
        source="handbook.md",
        doc_id="doc123",
        file_type=file_type,
        pages=pages or [Page(number=1, text=text)],
    )


def test_sections_do_not_bleed():
    chunks = chunk_document(_doc(HANDBOOK), ingested_at="2026-10-10T00:00:00Z")
    refund = [chunk for chunk in chunks if "Refund Policy" in str(chunk.metadata["section_path"])]
    remote = [chunk for chunk in chunks if "Remote Work" in str(chunk.metadata["section_path"])]
    assert refund and remote
    assert "30 days" in refund[0].body
    assert "three days" not in refund[0].body
    assert "10:00" not in refund[0].text
    assert remote[0].metadata["section_title"] == "Remote Work"
    assert remote[0].metadata["section_level"] == 2
    assert refund[0].metadata["page_start"] == 1
    assert refund[0].metadata["ingested_at"] == "2026-10-10T00:00:00Z"
    assert refund[0].metadata["source"] == "handbook.md"
    assert refund[0].metadata["content_hash"]


def test_long_section_overlaps_inside_the_same_heading():
    body = " ".join([f"Sentence number {index} stays in this section." for index in range(80)])
    text = f"# Policy\n\n{body}\n\n# Other\n\nThis other section mentions zebras only.\n"
    chunks = chunk_document(_doc(text), chunk_size=240, chunk_overlap=40)
    policy = [chunk for chunk in chunks if chunk.metadata["section_title"] == "Policy"]
    assert len(policy) > 1
    assert all(chunk.metadata["section_chunk_count"] == len(policy) for chunk in policy)
    assert all("zebras" not in chunk.body for chunk in policy)
    assert policy[0].metadata["chunk_in_section"] == 0
    assert policy[1].metadata["chunk_in_section"] == 1


def test_page_numbers_follow_pdf_pages():
    document = LoadedDocument(
        source="policy.pdf",
        doc_id="pdf1",
        file_type="pdf",
        pages=[
            Page(number=1, text="The office is on Pine Street."),
            Page(number=2, text="# Refund Policy\nRefunds within 30 days."),
        ],
    )
    chunks = chunk_document(document)
    refund = next(chunk for chunk in chunks if chunk.metadata["section_title"] == "Refund Policy")
    assert refund.metadata["page_start"] == 2
    assert refund.metadata["page_end"] == 2
    intro = next(chunk for chunk in chunks if "Pine Street" in chunk.body)
    assert intro.metadata["page_start"] == 1


def test_numbered_and_underline_headings():
    text = (
        "Overview\n========\n\nThis handbook covers refunds.\n\n"
        "1.2 Refunds\n\nRefunds within 30 days.\n"
    )
    chunks = chunk_document(_doc(text))
    titles = {chunk.metadata["section_title"] for chunk in chunks}
    assert "Overview" in titles
    refunds = next(chunk for chunk in chunks if str(chunk.metadata["section_title"]).startswith("1.2"))
    assert refunds.metadata["section_titles"] == ["overview", "1.2 refunds"]


def test_numbered_steps_stay_in_the_body():
    text = "1. Open the settings panel\nThen click save.\n"
    chunks = chunk_document(_doc(text))
    assert len(chunks) == 1
    assert "Open the settings panel" in chunks[0].body
    assert chunks[0].metadata["section_title"] == "Document"


@pytest.mark.parametrize("chunker", chunker_names())
@pytest.mark.parametrize(
    ("text", "facts"),
    [
        ("1. Refunds take 30 days\n\n2. Shipping costs 5 dollars\n\nThanks.", ["Refunds take 30 days", "Thanks"]),
        ("# Parts\n\n## Valve 7 is obsolete\n\n## Valve 8\n\nUse it.\n\n# Open on Mondays", ["Valve 7 is obsolete", "Use it", "Open on Mondays"]),
        ("CLOSED ON SUNDAYS", ["CLOSED ON SUNDAYS"]),
        ("Refunds take 30 days\n===\n\nMore\n===\n\ntext", ["Refunds take 30 days", "text"]),
    ],
)
def test_a_heading_with_nothing_under_it_is_indexed(chunker, text, facts):
    chunks = build_chunker(chunker, Settings()).chunk(load_bytes("a.md", text.encode()))
    stored = " ".join(chunk.text for chunk in chunks)
    assert [fact for fact in facts if fact not in stored] == []


def test_a_header_repeated_on_every_page_is_indexed_once():
    pages = [Page(number=n, text=f"ACME CORP CONFIDENTIAL\nUSER MANUAL\nStep {n} is here.") for n in range(1, 31)]
    chunks = chunk_document(_doc("", pages=pages))
    assert [chunk.body for chunk in chunks if "Step" not in chunk.body] == ["ACME CORP CONFIDENTIAL"]
    assert len(chunks) == 31


def test_the_same_empty_heading_under_two_parents_is_indexed_twice():
    chunks = chunk_document(_doc("# Valve 7\n\n## Obsolete\n\n# Valve 8\n\n## Obsolete"))
    assert [chunk.metadata["section_path"] for chunk in chunks] == ["Valve 7 > Obsolete", "Valve 8 > Obsolete"]


@pytest.mark.parametrize("text", ["# Closed on Sundays\n\n---", "# Closed on Sundays\n\n## ***\n\n# Next\n\ntext"])
def test_a_separator_is_not_text_under_a_heading(text):
    assert "Closed on Sundays" in chunk_document(_doc(text))[0].body


def test_a_very_long_heading_line_is_text():
    chunks = chunk_document(_doc("# " + "word " * 20_000))
    assert sum(len(chunk.text) for chunk in chunks) < 200_000


def test_offsets_and_pages_around_a_heading_with_nothing_under_it():
    pages = [Page(number=1, text="# One\nfirst\n# Closed on Sundays"), Page(number=2, text="# Two\nsecond")]
    chunks = chunk_document(_doc("", pages=pages))
    joined = "first\nClosed on Sundays\nsecond"
    assert [joined[chunk.metadata["char_start"] : chunk.metadata["char_end"]] for chunk in chunks] == [chunk.body for chunk in chunks]
    assert [(chunk.metadata["page_start"], chunk.metadata["page_end"]) for chunk in chunks] == [(1, 1), (1, 1), (2, 2)]


def test_a_heading_that_only_introduces_others_is_not_a_chunk():
    chunks = SectionAwareChunker(800, 0).chunk(load_bytes("a.md", b"# Handbook\n\n## Refunds\n\nWithin 30 days."))
    assert [(chunk.metadata["section_path"], chunk.body) for chunk in chunks] == [("Handbook > Refunds", "Within 30 days.")]


@pytest.mark.parametrize(
    "block",
    [
        "```yaml\n# default value\nreplicas: 3\nNAME READY\n---\n```",
        "~~~\n# default value\n```\n# still code\n~~~",
        "  ````sh\n  # default value\n  ```\n  # still code\n  ````",
    ],
)
def test_a_comment_in_a_code_block_is_not_a_heading(block):
    chunks = chunk_document(_doc(f"# Scaling\n\n## Replicas\n\nSet them so:\n\n{block}\n\nThen apply it.\n\n## Limits\n\nTen."))
    assert [chunk.metadata["section_path"] for chunk in chunks] == ["Scaling > Replicas", "Scaling > Limits"]
    assert "# default value" in chunks[0].body
    assert "Then apply it." in chunks[0].body


def test_a_code_block_can_go_on_over_a_page():
    pages = [Page(number=1, text="# Scaling\n```\n# one"), Page(number=2, text="# two\n```\n# Limits\nTen.")]
    chunks = chunk_document(_doc("", pages=pages))
    assert [(chunk.metadata["section_path"], chunk.metadata["page_start"], chunk.metadata["page_end"]) for chunk in chunks] == [
        ("Scaling", 1, 2), ("Limits", 2, 2),
    ]


def test_lines_of_tildes_in_plain_text_are_not_code():
    text = "~~~~~~~~\nREFUND POLICY\n~~~~~~~~\n30 days.\n~~~~~~~~\nSHIPPING COSTS\n~~~~~~~~\n5 dollars."
    chunks = chunk_document(_doc(text, file_type="txt"))
    assert [chunk.metadata["section_title"] for chunk in chunks if chunk.metadata["section_level"]] == ["REFUND POLICY", "SHIPPING COSTS"]


@pytest.mark.parametrize(
    "text",
    [
        "```\n# Refunds\n\n30 days.",
        "```inline``` code\n\n# Refunds\n\n30 days.\n\n```\ncode\n```",
        "```sh\nnever closed\n\n# Refunds\n\n30 days.\n\n```yaml\na: 1\n```",
        "```sh\nnever closed\n\n# Refunds\n\n30 days.\n\n- ```\n  a: 1\n  ```",
        "- ```sh\n  # one\n  ```\n\n# Refunds\n\n30 days.\n\n```yaml\n# two\n```",
        "1. ```\n   # one\n   ```\n\n# Refunds\n\n30 days.\n\n```\n# two\n```",
    ],
)
def test_a_fence_that_does_not_open_a_block_hides_no_heading(text):
    assert chunk_document(_doc(text))[-1].metadata["section_title"] == "Refunds"
