"""Memory persists across instances and is tenant-owned; the planner resolves and splits."""

from pathlib import Path

import pytest

from contextly.agent.memory import ConversationMemory, ThreadOwnershipError, Turn
from contextly.agent.planner import HeuristicPlanner


def test_memory_survives_reopening_and_records_runs(tmp_path: Path):
    path = tmp_path / "agent.db"
    first = ConversationMemory(path)
    first.append("t1", "acme", "user", "What is a DaemonSet?")
    first.append("t1", "acme", "assistant", "It runs a Pod per node.", [{"chunk_id": "c1"}])
    first.record_run("r1", "t1", "acme", "What is a DaemonSet?", "running", ["plan"])
    reopened = ConversationMemory(path)
    history = reopened.history("t1", "acme")
    assert [turn.role for turn in history] == ["user", "assistant"]
    assert history[1].citations == [{"chunk_id": "c1"}]
    assert reopened.run("r1")["status"] == "running"


def test_another_tenant_cannot_read_or_extend_a_thread():
    memory = ConversationMemory()
    memory.append("t1", "acme", "user", "secret question")
    with pytest.raises(ThreadOwnershipError):
        memory.history("t1", "globex")
    with pytest.raises(ThreadOwnershipError):
        memory.append("t1", "globex", "user", "hi")


def test_planner_splits_compound_messages_and_resolves_pronouns():
    planner = HeuristicPlanner()
    assert planner.plan("What is a DaemonSet? How does a CronJob schedule Jobs?", []) == [
        "What is a DaemonSet?",
        "How does a CronJob schedule Jobs?",
    ]
    history = [Turn("user", "What is a DaemonSet used for?", []), Turn("assistant", "...", [])]
    (resolved,) = planner.plan("How do I stop it from running on some nodes?", history)
    assert "daemonset" in resolved.lower()
    cited = [Turn("user", "How many days a week can employees work remotely?", []),
             Turn("assistant", "Three days.", [{"section_title": "Remote Work"}])]
    (follow_up,) = planner.plan("What are its core hours?", cited)
    assert follow_up == "What are its core hours (about: Remote Work)?"
    assert planner.plan("How do I stop it from running on some nodes?", []) == [
        "How do I stop it from running on some nodes?"
    ]
