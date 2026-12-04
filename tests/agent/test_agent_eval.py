"""Agent-eval scoring: declines must name the question; task construction is diverse and complete."""

from contextly.agent.evaluate import AgentTask, Part, _run, compound_tasks, declined_by_name
from contextly.agent.graph import AgentAnswer
from contextly.generation.generator import NO_INFORMATION
from contextly.evaluation.golden import Evidence, GoldenItem


def test_a_decline_must_name_the_unanswerable_question():
    answer = ("A CronJob creates Jobs [cron.md | CronJob | 0].\n\n"
              "No. The indexed documents do not contain information about: What does EKS cost per hour?")
    assert declined_by_name(answer, "What does EKS cost per hour?")
    assert not declined_by_name(answer, "What is the default PID limit per Pod?")
    assert not declined_by_name("EKS costs $0.10 per hour.", "What does EKS cost per hour?")


def test_compound_tasks_reach_the_count_and_mixed_tasks_avoid_repeated_questions():
    answerable = [
        GoldenItem(id=f"a{i}", question=f"q{i}", answerable=True, answer="x",
                   evidence=(Evidence(f"page{i % 5}.md", "quote"),))
        for i in range(40)
    ]
    pricing = [GoldenItem(id=f"p{i}", question="How much does EKS cost per hour?", answerable=False, category="out-of-scope")
               for i in range(4)]
    near = [GoldenItem(id=f"n{i}", question=question, answerable=False, category="near-miss")
            for i, question in enumerate(["Default kubelet PID limit?", "Maximum scheduling gates per Pod?",
                                          "Konnectivity server port number?"])]
    tasks = compound_tasks(answerable + pricing + near, count=20, mixed=5)
    assert sum(t.kind == "compound" for t in tasks) == 20
    mixed = [t for t in tasks if t.kind == "mixed"]
    bad_ids = [t.id.split("+")[1] for t in mixed]
    assert bad_ids[:3] == ["n0", "n1", "n2"]
    assert sum(i.startswith("p") for i in bad_ids) == 1


class _Replies:
    def __init__(self, answer: str) -> None:
        self.answer = answer

    def ask(self, message, thread_id=None):
        return AgentAnswer(run_id="r", thread_id="t", answer=self.answer, citations=[], questions=[message],
                           findings=[], trace=["research: x -> refused"])


def test_the_exact_refusal_declines_an_unanswerable_task():
    task = AgentTask("F-1", "follow-up-decline", ((Part("What is the price of GKE Autopilot per vCPU?", False),),))
    result = _run(_Replies(NO_INFORMATION), task, memory=True)  # type: ignore[arg-type]
    assert result.declined_correctly and not result.hallucinated and result.success


def test_a_partial_decline_of_another_question_is_still_a_hallucination():
    task = AgentTask("M-1", "mixed", ((Part("What is the price of GKE Autopilot per vCPU?", False),),))
    answer = "No. The indexed documents do not contain information about: how DaemonSets schedule pods"
    result = _run(_Replies(answer), task, memory=True)  # type: ignore[arg-type]
    assert result.hallucinated
