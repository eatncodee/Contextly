"""Contextly: section-aware ingestion and grounded generation."""

from contextly.config import Settings
from contextly.app import ProductionRAG

__all__ = ["ProductionRAG", "Settings"]


def main() -> None:
    from contextly.interfaces.cli import main as cli_main

    cli_main()
