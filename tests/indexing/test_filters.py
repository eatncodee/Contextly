"""Filters become a store predicate. They are not applied after a full scan."""

from contextly.indexing.filters import MetadataFilter, parse_filter_expression


def test_chroma_where_clause_combines_with_and():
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


def test_pgvector_sql_uses_the_same_fields():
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


def test_parse_filter_expression_reads_single_tokens():
    parsed = parse_filter_expression("source:handbook.md section:Refund file_type:md")
    assert parsed.source == "handbook.md"
    assert parsed.section == "Refund"
    assert parsed.file_type == "md"
