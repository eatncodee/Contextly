"""Rewrite variants are extra searches. The original question stays first."""

import pytest

from contextly.config import Settings
from contextly.generation.rewrite import HeuristicRewriter, build_rewriter


def test_heuristic_rewrite_keeps_the_original_question():
    rewritten = HeuristicRewriter().rewrite("How long do customers have to request a refund?")
    assert rewritten[0] == "How long do customers have to request a refund?"
    assert "long customers request refund" in rewritten


def test_gemini_rewrite_requires_a_key():
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        build_rewriter(Settings(query_rewrite="gemini", gemini_api_key=None))
