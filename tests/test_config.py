"""Environment defaults: fixed chunking, Chroma until a database URL exists."""

from contextly.config import Settings


def test_env_uses_fixed_chunker_and_chroma_until_the_database_url(monkeypatch):
    for name in (
        "DATABASE_URL",
        "PGVECTOR_URL",
        "VECTOR_STORE",
        "CHUNKER",
        "GEMINI_API_KEY",
        "key",
        "EMBEDDING_PROVIDER",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = Settings.from_env()
    assert settings.chunker == "fixed"
    assert settings.database_url is None
    assert settings.resolved_vector_store() == "chroma"
    assert settings.resolved_embedding_provider() == "local-hash"

    monkeypatch.setenv("DATABASE_URL", "postgresql://user:secret@localhost:5432/contextly")
    selected = Settings.from_env()
    assert selected.resolved_vector_store() == "pgvector"
    assert selected.database_url == "postgresql://user:secret@localhost:5432/contextly"

    monkeypatch.delenv("DATABASE_URL")
    monkeypatch.setenv("VECTOR_STORE", "pgvector")
    try:
        Settings.from_env().resolved_vector_store()
        raised = False
    except ValueError:
        raised = True
    assert raised
