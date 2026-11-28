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


def test_profile_overlays_settings_from_tables(tmp_path):
    profile = tmp_path / "exp.toml"
    profile.write_text(
        'name = "exp"\ndescription = "x"\n'
        '[retrieve]\nretriever = "hybrid"\ncandidate_k = 30\n'
        '[ingest]\nchroma_path = "idx"\n',
        encoding="utf-8",
    )
    settings = Settings(chunker="section").with_profile(profile)
    assert settings.profile == "exp"
    assert settings.retriever == "hybrid"
    assert settings.candidate_k == 30
    assert str(settings.chroma_path) == "idx"
    assert settings.chunker == "section"


def test_profile_with_an_unknown_key_is_rejected(tmp_path):
    profile = tmp_path / "typo.toml"
    profile.write_text('[retrieve]\nretreiver = "dense"\n', encoding="utf-8")
    try:
        Settings().with_profile(profile)
        raised = False
    except ValueError as exc:
        raised = "retreiver" in str(exc)
    assert raised


def test_profile_variable_is_applied(monkeypatch):
    from contextly.config import load_settings

    monkeypatch.setenv("PROFILE", "profiles/baseline.toml")
    settings = load_settings()
    assert settings.profile == "baseline"
    assert settings.reranker == "none"
    assert settings.generator == "extractive"
