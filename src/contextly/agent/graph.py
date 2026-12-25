"""A research agent over the RAG pipeline, built as a LangGraph state machine.

    load_memory -> plan -> research (loops per sub-question) -> compose -> save_memory

The agent never writes facts itself. Each sub-question goes through the full
cited RAG path, so every sentence in the final answer carries a citation
from that path, and a sub-question the documents cannot answer is declined
by name. Step and token limits bound every run, a failing tool call is
recorded and skipped rather than crashing the run, and each step is
persisted so an interrupted run can be inspected.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import TypedDict

from contextly.agent.memory import ConversationMemory
from contextly.agent.planner import Planner
from contextly.app import ProductionRAG
from contextly.domain import Citation
from contextly.generation.generator import NO_INFORMATION, declines
from contextly.logs import get_logger, log_context
from contextly.security import ANONYMOUS, Principal

logger = get_logger(__name__)


class Finding(TypedDict):
    question: str
    answer: str
    refused: bool
    citations: list[dict]
    tokens: int
    error: str


class AgentState(TypedDict, total=False):
    principal: Principal
    run_id: str
    thread_id: str
    message: str
    history: list[dict]  # role, content, citations
    questions: list[str]
    cursor: int
    findings: list[Finding]
    tokens: int
    answer: str
    citations: list[dict]
    trace: list[str]
    stopped: str


@dataclass
class AgentAnswer:
    run_id: str
    thread_id: str
    answer: str
    citations: list[Citation]
    questions: list[str]
    findings: list[Finding]
    trace: list[str] = field(default_factory=list)
    stopped: str = ""


class ResearchAgent:
    def __init__(
        self,
        rag: ProductionRAG,
        planner: Planner,
        memory: ConversationMemory,
        max_steps: int = 4,
        max_tokens: int | None = None,
    ) -> None:
        from langgraph.graph import END, START, StateGraph

        self.rag = rag
        self.planner = planner
        self.memory = memory
        self.max_steps = max_steps
        self.max_tokens = max_tokens
        graph = StateGraph(AgentState)
        graph.add_node("load_memory", self._load_memory)
        graph.add_node("plan", self._plan)
        graph.add_node("research", self._research)
        graph.add_node("compose", self._compose)
        graph.add_node("save_memory", self._save_memory)
        graph.add_edge(START, "load_memory")
        graph.add_edge("load_memory", "plan")
        graph.add_edge("plan", "research")
        graph.add_conditional_edges("research", self._next, {"research": "research", "compose": "compose"})
        graph.add_edge("compose", "save_memory")
        graph.add_edge("save_memory", END)
        self.graph = graph.compile()

    def ask(self, message: str, thread_id: str | None = None, principal: Principal = ANONYMOUS) -> AgentAnswer:
        run_id = uuid.uuid4().hex[:12]
        thread = thread_id or uuid.uuid4().hex[:12]
        state: AgentState = {"run_id": run_id, "thread_id": thread, "message": message, "trace": [], "principal": principal}
        started = time.perf_counter()
        with log_context(run_id=run_id, tenant=principal.tenant):
            final = self.graph.invoke(state)
            logger.info(
                "agent.finished",
                questions=len(final.get("questions", [])),
                refused=declines(final.get("answer", NO_INFORMATION)),
                reason=final.get("stopped", "").replace(" ", "_") or "complete",
                tokens=final.get("tokens", 0),
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )
        by_id = {citation["chunk_id"]: citation for citation in final.get("citations", [])}
        return AgentAnswer(
            run_id=run_id,
            thread_id=thread,
            answer=final.get("answer", NO_INFORMATION),
            citations=[Citation(**citation) for citation in by_id.values()],
            questions=final.get("questions", []),
            findings=final.get("findings", []),
            trace=final.get("trace", []),
            stopped=final.get("stopped", ""),
        )

    def _load_memory(self, state: AgentState) -> AgentState:
        turns = self.memory.history(state["thread_id"], state["principal"].tenant)
        return {"history": [{"role": t.role, "content": t.content, "citations": t.citations} for t in turns], "trace": [*state["trace"], f"memory: {len(turns)} turns"]}

    def _plan(self, state: AgentState) -> AgentState:
        from contextly.agent.memory import Turn

        history = [Turn(item["role"], item["content"], item.get("citations", [])) for item in state.get("history", [])]
        questions = self.planner.plan(state["message"], history)
        self._persist(state, "running", [*state["trace"], f"plan: {questions}"])
        return {"questions": questions, "cursor": 0, "findings": [], "tokens": 0,
                "trace": [*state["trace"], f"plan[{self.planner.name}]: {len(questions)} question(s)"]}

    def _research(self, state: AgentState) -> AgentState:
        question = state["questions"][state["cursor"]]
        finding: Finding = {"question": question, "answer": NO_INFORMATION, "refused": True, "citations": [], "tokens": 0, "error": ""}
        try:
            result = self.rag.query(question, principal=state["principal"])
            finding["answer"] = result.answer
            finding["refused"] = declines(result.answer)
            finding["citations"] = [citation.as_dict() for citation in result.citations]
            finding["tokens"] = int(result.pipeline.get("tokens", "0") or 0)
        except Exception as exc:
            logger.exception("agent.tool_failed")
            finding["error"] = f"{type(exc).__name__}: {exc}"
        trace = [*state["trace"], f"research: {question!r} -> {'refused' if finding['refused'] else 'answered'}"
                 + (f" ({finding['error']})" if finding["error"] else "")]
        self._persist(state, "running", trace)
        return {"findings": [*state["findings"], finding], "cursor": state["cursor"] + 1,
                "tokens": state["tokens"] + finding["tokens"], "trace": trace}

    def _next(self, state: AgentState) -> str:
        if state["cursor"] >= len(state["questions"]):
            return "compose"
        if state["cursor"] >= self.max_steps:
            return "compose"
        if self.max_tokens is not None and state["tokens"] >= self.max_tokens:
            return "compose"
        return "research"

    def _compose(self, state: AgentState) -> AgentState:
        findings = state["findings"]
        answered = [f for f in findings if not f["refused"]]
        skipped = state["questions"][len(findings):]
        if not answered:
            answer = NO_INFORMATION
        else:
            parts = [f["answer"] for f in answered]
            missing = [f["question"] for f in findings if f["refused"]] + skipped
            if missing:
                parts.append("No. The indexed documents do not contain information about: " + "; ".join(missing))
            answer = "\n\n".join(parts)
        citations = [citation for f in answered for citation in f["citations"]]
        stopped = "step limit" if skipped and len(findings) >= self.max_steps else ("token budget" if skipped else "")
        return {"answer": answer, "citations": citations, "stopped": stopped,
                "trace": [*state["trace"], f"compose: {len(answered)}/{len(state['questions'])} answered"]}

    def _save_memory(self, state: AgentState) -> AgentState:
        tenant = state["principal"].tenant
        self.memory.append(state["thread_id"], tenant, "user", state["message"])
        self.memory.append(state["thread_id"], tenant, "assistant", state["answer"], state.get("citations", []))
        trace = [*state["trace"], "memory: saved"]
        self._persist(state, "done", trace)
        return {"trace": trace}

    def _persist(self, state: AgentState, status: str, trace: list[str]) -> None:
        self.memory.record_run(state["run_id"], state["thread_id"], state["principal"].tenant, state["message"], status, trace)


def build_agent(rag: ProductionRAG, memory: ConversationMemory | None = None) -> ResearchAgent:
    from contextly.agent.planner import build_planner

    settings = rag.settings
    budget = settings.max_request_tokens * settings.agent_max_steps if settings.max_request_tokens else None
    return ResearchAgent(
        rag,
        build_planner(settings),
        memory or ConversationMemory(settings.agent_memory_path),
        max_steps=settings.agent_max_steps,
        max_tokens=budget,
    )
