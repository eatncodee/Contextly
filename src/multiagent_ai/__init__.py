"""Production RAG: section-aware ingestion and grounded generation."""

from multiagent_ai.config import Settings
from multiagent_ai.rag import ProductionRAG

__all__ = ["ProductionRAG", "Settings"]


def main() -> None:
    from multiagent_ai.cli import main as cli_main

    cli_main()
