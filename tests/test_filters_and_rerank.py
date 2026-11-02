from contextly.generation.reranker import HybridReranker
from contextly.indexing.filters import MetadataFilter, parse_filter_expression
from contextly.models import RetrievedChunk


def test_filter_where_clause_combines_with_and():
    where = MetadataFilter(
        source=["handbook.md", "policy.pdf"],
        file_type="md",
        section="Refund",
        section_level_max=2,
        page_min=1,
        page_max=4,
    ).to_where()
    assert where is not None
    assert {"source": {"$in": ["handbook.md", "policy.pdf"]}} in where["$and"]
    assert {"section_titles": {"$contains": "refund"}} in where["$and"]
    assert {"section_level": {"$lte": 2}} in where["$and"]
    assert {"page_start": {"$gte": 1}} in where["$and"]
    assert {"page_end": {"$lte": 4}} in where["$and"]
    assert MetadataFilter().to_where() is None


def test_filter_sql_matches_the_where_clause():
    clause, params = MetadataFilter(
        source=["handbook.md", "policy.pdf"],
        file_type="md",
        section="Refund",
        section_level_max=2,
        page_min=1,
        page_max=4,
    ).to_sql()
    assert "metadata->>'source' = ANY(%s)" in clause
    assert "metadata->>'file_type' = %s" in clause
    assert "metadata->'section_titles' @> %s::jsonb" in clause
    assert "(metadata->>'section_level')::int <= %s" in clause
    assert "(metadata->>'page_start')::int >= %s" in clause
    assert "(metadata->>'page_end')::int <= %s" in clause
    assert params[0] == ["handbook.md", "policy.pdf"]
    assert params[2] == '["refund"]'
    assert MetadataFilter().to_sql() == ("", [])


def test_parse_filter_expression():
    parsed = parse_filter_expression("source:handbook.md section:Refund file_type:md")
    assert parsed.source == "handbook.md"
    assert parsed.section == "Refund"
    assert parsed.file_type == "md"


def test_reranker_prefers_lexical_match_when_semantic_scores_tie():
    hits = [
        RetrievedChunk(
            id="remote",
            text="[Remote Work]\nEmployees may work remotely three days a week.",
            metadata={"section_title": "Remote Work"},
            score=0.5,
        ),
        RetrievedChunk(
            id="refund",
            text="[Refund Policy]\nCustomers may request a refund within 30 days.",
            metadata={"section_title": "Refund Policy"},
            score=0.5,
        ),
    ]
    ranked = HybridReranker().rerank("refund within 30 days", hits, top_k=2)
    assert ranked[0].id == "refund"
    if len(ranked) > 1:
        assert ranked[0].rerank_score > ranked[1].rerank_score
