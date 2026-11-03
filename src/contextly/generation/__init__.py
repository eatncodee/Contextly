"""Phase 2: turn a question into a cited answer.

The order is rewrite, metadata filter, nearest-neighbor search, hybrid rerank,
then grounded generation. This package does not load files.
"""

from contextly.generation.pipeline import answer_question

__all__ = ["answer_question"]
