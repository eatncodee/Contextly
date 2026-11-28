"""The agent answers through the cited RAG path, declines by name, and stays bounded."""

from pathlib import Path

import pytest

pytest.importorskip("langgraph")

from contextly.agent.graph import ResearchAgent
from contextly.agent.memory import ConversationMemory
from contextly.agent.planner import HeuristicPlanner
from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.generation.generator import NO_INFORMATION
from contextly.security import Principal


@pytest.fixture
def rag(tmp_path: Path) -> ProductionRAG:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "daemonset.md").write_text(
        "# DaemonSet\n\nA DaemonSet ensures that all nodes run a copy of a Pod.\n\n"
        "## Running Pods on select nodes\n\nIf you specify a nodeSelector, the DaemonSet controller creates Pods "
        "only on nodes that match that node selector.\n",
        encoding="utf-8",
    )
    (corpus / "cronjob.md").write_text(
        "# CronJob\n\nA CronJob creates Jobs on a repeating schedule written in Cron format.\n", encoding="utf-8"
    )
    service = ProductionRAG(
        Settings(embedding_provider="local-hash", chroma_path=tmp_path / "chroma", vector_store="chroma",
                 chunker="section", generator="extractive", top_k=3)
    )
    service.ingest(corpus)
    return service


def _agent(rag: ProductionRAG, **kwargs) -> ResearchAgent:
    return ResearchAgent(rag, HeuristicPlanner(), ConversationMemory(), **kwargs)


def test_compound_question_is_answered_part_by_part_with_citations(rag: ProductionRAG):
    reply = _agent(rag).ask("What does a DaemonSet ensure? What does a CronJob create?")
    assert len(reply.questions) == 2
    assert {citation.source for citation in reply.citations} == {"daemonset.md", "cronjob.md"}
    assert reply.trace[-1] == "memory: saved"


def test_unanswerable_part_is_declined_by_name(rag: ProductionRAG):
    reply = _agent(rag).ask("What does a CronJob create? What is the price of an EKS cluster per hour?")
    assert "do not contain information about: What is the price of an EKS cluster per hour?" in reply.answer
    assert all(citation.source == "cronjob.md" for citation in reply.citations)


def test_fully_unanswerable_message_returns_the_refusal(rag: ProductionRAG):
    reply = _agent(rag).ask("What is the price of an EKS cluster per hour?")
    assert reply.answer == NO_INFORMATION
    assert reply.citations == []


def test_follow_up_uses_memory_of_the_thread(rag: ProductionRAG):
    agent = _agent(rag)
    first = agent.ask("What is a DaemonSet?")
    second = agent.ask("How do I make it run only on some nodes?", thread_id=first.thread_id)
    assert "daemonset" in second.questions[0].lower()
    assert any(citation.source == "daemonset.md" for citation in second.citations)


def test_step_limit_bounds_the_run(rag: ProductionRAG):
    reply = _agent(rag, max_steps=1).ask("What does a DaemonSet ensure? What does a CronJob create?")
    assert sum(line.startswith("research") for line in reply.trace) == 1
    assert reply.stopped == "step limit"
    assert "What does a CronJob create?" in reply.answer


def test_a_failing_tool_call_is_recorded_not_raised(rag: ProductionRAG, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("index offline")

    monkeypatch.setattr(rag, "query", boom)
    reply = _agent(rag).ask("What does a DaemonSet ensure?")
    assert reply.answer == NO_INFORMATION
    assert "RuntimeError: index offline" in reply.trace[-3]


def test_agent_runs_inside_the_callers_tenant(rag: ProductionRAG):
    reply = _agent(rag).ask("What does a DaemonSet ensure?", principal=Principal(tenant="globex"))
    assert reply.answer == NO_INFORMATION


def test_concurrent_asks_on_one_agent_keep_their_own_tenant(rag: ProductionRAG, monkeypatch):
    import threading

    seen: list[tuple[str, str]] = []
    original = rag.query
    gate = threading.Barrier(2)

    def spy(question, principal=None, **kwargs):
        gate.wait(timeout=5)
        seen.append((question, principal.tenant))
        return original(question, principal=principal, **kwargs)

    monkeypatch.setattr(rag, "query", spy)
    agent = _agent(rag)
    threads = [
        threading.Thread(target=agent.ask, args=(f"question from {tenant}?",), kwargs={"principal": Principal(tenant=tenant)})
        for tenant in ("acme", "globex")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(seen) == [("question from acme?", "acme"), ("question from globex?", "globex")]
