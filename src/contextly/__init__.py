"""Contextly: section-aware ingestion and grounded generation."""

from contextly.app import ProductionRAG
from contextly.config import Settings

__all__ = ["ProductionRAG", "Settings"]


def main() -> None:
    from contextly.interfaces.cli import main as cli_main

    cli_main()
