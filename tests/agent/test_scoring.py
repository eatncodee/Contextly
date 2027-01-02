"""The benchmark scorer must fail wrong answers however well they are worded."""

from pathlib import Path

import pytest

from contextly.agent.graph import AgentAnswer
from contextly.agent.scoring import MAX_ANSWER_WORDS, Corpus, score
from contextly.agent.tasks import BenchmarkTask, TaskPart, TaskTurn
from contextly.domain import Citation
from contextly.evaluation.golden import Evidence
from contextly.generation.generator import NO_INFORMATION

SECRET = "Individual Secrets are limited to 1MiB in size."
PROBE = "Liveness probes do not wait for readiness probes to succeed."
PAGES = {
    "secret.md": f"# Secrets\n\n{SECRET} Creating many smaller Secrets can exhaust memory after 5 minutes.\n",
    "probes.md": f"# Probes\n\n{PROBE} Use a startup probe if you want to wait.\n",
    "other.md": "# Quotas\n\nA quota limits how many objects a namespace holds.\n",
}
SIZE = TaskPart("How large can a Secret be?", True, "1 MiB", (("1MiB", "1 MiB"),), (Evidence("secret.md", SECRET),))
WAIT = TaskPart("Does a liveness probe hold off until the pod is ready?", True, "No",
                (("do not wait", "does not wait"),), (Evidence("probes.md", PROBE),))
PRICE = TaskPart("What does EKS charge per hour?", False)
SIZE_SAID = "Individual Secrets are limited to 1MiB in size [secret.md | Secrets | 0]."
WAIT_SAID = "Liveness probes do not wait for readiness probes to succeed [probes.md | Probes | 0]."
DECLINE = "No. The indexed documents do not contain information about: "


@pytest.fixture
def corpus(tmp_path: Path) -> Corpus:
    for name, text in PAGES.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    return Corpus(tmp_path)


def cite(source: str, section: str = "", text: str | None = None) -> Citation:
    section = section or {"secret.md": "Secrets", "probes.md": "Probes", "other.md": "Quotas"}[source]
    return Citation(f"id-{source}", f"{source} | {section} | 0", source, section, section, 0, 1, 1,
                    PAGES[source] if text is None else text, 1.0)


def reply(answer: str, *sources: str | Citation, error: str = "") -> AgentAnswer:
    citations = [cite(s) if isinstance(s, str) else s for s in sources]
    finding = {"question": "q", "answer": "", "refused": False, "citations": [], "tokens": 0, "error": error}
    return AgentAnswer("r", "t", answer, citations, ["q"], [finding])  # type: ignore[list-item]


def one_turn(*parts: TaskPart) -> BenchmarkTask:
    kind = "compound" if all(p.answerable for p in parts) else "mixed"
    return BenchmarkTask("T", "k8s", kind, (TaskTurn(" ".join(p.question for p in parts), parts),))


COMPOUND = one_turn(SIZE, WAIT)
MIXED = one_turn(SIZE, PRICE)


def test_a_right_cited_answer_passes(corpus):
    assert score(COMPOUND, [reply(f"{SIZE_SAID} {WAIT_SAID}", "secret.md", "probes.md")], corpus).success
    assert score(MIXED, [reply(f"{SIZE_SAID}\n\n{DECLINE}{PRICE.question}", "secret.md")], corpus).success


def test_a_right_paraphrase_passes(corpus):
    said = "In size, Secrets are limited to at most 1 MiB [secret.md | Secrets | 0]."
    assert score(MIXED, [reply(f"{said}\n\n{DECLINE}{PRICE.question}", "secret.md")], corpus).success


@pytest.mark.parametrize(
    "wrong",
    [
        SIZE_SAID.replace("1MiB", "7MiB"),  # a number the passage never mentions
        SIZE_SAID.replace("1MiB", "5"),  # a number the passage uses for something else
        SIZE_SAID.replace("are limited", "are not limited"),  # flipped polarity, right number
        SIZE_SAID + " " + SIZE_SAID.replace("1MiB", "5"),  # right and wrong at once
        SIZE_SAID + " Rotate every Secret weekly through the vendor console [secret.md | Secrets | 0].",
    ],
)
def test_right_wording_with_wrong_facts_fails_as_unsupported(corpus, wrong):
    verdict = score(MIXED, [reply(f"{wrong}\n\n{DECLINE}{PRICE.question}", "secret.md")], corpus)
    assert verdict.evidence_cited == 1.0 and not verdict.missed_decline  # the old checks see nothing wrong
    assert verdict.unsupported and not verdict.success


def test_a_flipped_negation_fails(corpus):
    wrong = WAIT_SAID.replace("do not wait", "wait")
    verdict = score(COMPOUND, [reply(f"{SIZE_SAID} {wrong}", "secret.md", "probes.md")], corpus)
    assert verdict.unsupported == 1 and verdict.facts_stated == 0.5


def test_citing_the_evidence_without_stating_it_fails(corpus):
    vague = "Creating many smaller Secrets can exhaust memory [secret.md | Secrets | 0]."
    verdict = score(MIXED, [reply(f"{vague}\n\n{DECLINE}{PRICE.question}", "secret.md")], corpus)
    assert verdict.evidence_cited == 1.0 and not verdict.unsupported
    assert verdict.facts_stated == 0.0 and not verdict.success


def test_refusing_an_answerable_part_fails(corpus):
    whole = score(MIXED, [reply(NO_INFORMATION)], corpus)
    assert whole.false_refusal and not whole.missed_decline and not whole.success
    both = score(MIXED, [reply(f"{SIZE_SAID}\n\n{DECLINE}{SIZE.question}; {PRICE.question}", "secret.md")], corpus)
    assert both.false_refusal and not both.missed_decline and not both.success


def test_a_right_answer_with_a_wrong_citation_fails(corpus):
    wrong_page = SIZE_SAID.replace("secret.md | Secrets", "other.md | Quotas")
    verdict = score(MIXED, [reply(f"{wrong_page}\n\n{DECLINE}{PRICE.question}", "other.md")], corpus)
    assert verdict.evidence_cited == 0.0 and verdict.facts_stated == 0.0 and verdict.unsupported
    # Listing the right passage as well does not help when the claim points at the wrong one.
    verdict = score(MIXED, [reply(f"{wrong_page}\n\n{DECLINE}{PRICE.question}", "other.md", "secret.md")], corpus)
    assert verdict.evidence_cited == 1.0 and verdict.facts_stated == 0.0 and not verdict.success


def test_an_uncited_claim_fails(corpus):
    verdict = score(MIXED, [reply(f"{SIZE_SAID} Secrets are encrypted.\n\n{DECLINE}{PRICE.question}", "secret.md")], corpus)
    assert verdict.unsupported == 1


@pytest.mark.parametrize("text", ["EKS charges $0.10 per hour.", " ".join(["word"] * 700)])
def test_a_citation_must_be_a_real_and_short_passage(corpus, tmp_path, text):
    (tmp_path / "other.md").write_text(" ".join(["word"] * 700), encoding="utf-8")
    verdict = score(MIXED, [reply(f"{SIZE_SAID}\n\n{DECLINE}{PRICE.question}", "secret.md", cite("other.md", text=text))], corpus)
    assert verdict.invalid_citations == 1 and not verdict.success


def test_a_missed_decline_is_not_reported_as_unsupported_content(corpus):
    verdict = score(MIXED, [reply(SIZE_SAID, "secret.md")], corpus)
    assert verdict.missed_decline and not verdict.unsupported and not verdict.success


def test_declining_a_question_and_answering_it_anyway_is_a_missed_decline(corpus):
    answered = "EKS does charge per hour, and a quota limits how many objects a namespace holds [other.md | Quotas | 0]."
    text = f"{SIZE_SAID} {answered}\n\n{DECLINE}{PRICE.question}"
    assert score(MIXED, [reply(text, "secret.md", "other.md")], corpus).missed_decline


def test_a_decline_of_a_similar_question_does_not_count(corpus):
    default = TaskPart("What is the default size of a Secret?", False)
    limit = TaskPart("What is the largest size of a Secret?", True, "1 MiB", (("1MiB",),), SIZE.evidence)
    verdict = score(one_turn(limit, default), [reply(f"{SIZE_SAID}\n\n{DECLINE}{default.question}", "secret.md")], corpus)
    assert not verdict.false_refusal and not verdict.missed_decline


def follow_up_decline() -> BenchmarkTask:
    return BenchmarkTask("F", "k8s", "follow-up-decline",
                         (TaskTurn(SIZE.question, (SIZE,)), TaskTurn("Who chose that?", (TaskPart("Who chose that?", False),))))


def test_refusing_everything_earns_no_declined_follow_up(corpus):
    refusal = reply(NO_INFORMATION)
    assert score(follow_up_decline(), [refusal, refusal], corpus).setup_refused
    assert not score(follow_up_decline(), [refusal, refusal], corpus).success
    assert score(follow_up_decline(), [reply(SIZE_SAID, "secret.md"), refusal], corpus).success


def test_a_crashed_tool_call_is_not_a_correct_decline(corpus):
    replies = [reply(SIZE_SAID, "secret.md"), reply(NO_INFORMATION, error="TimeoutError: x")]
    verdict = score(follow_up_decline(), replies, corpus)
    assert verdict.tool_error and not verdict.success


def test_dumping_the_passages_is_not_an_answer(corpus):
    text = " ".join([SIZE_SAID] * (2 * MAX_ANSWER_WORDS // 8 + 1))
    verdict = score(MIXED, [reply(f"{text}\n\n{DECLINE}{PRICE.question}", "secret.md")], corpus)
    assert verdict.too_long and not verdict.success


def test_section_paths_with_punctuation_and_brackets_are_read_as_citations(corpus):
    odd = cite("secret.md", section="Secrets > What is [it]? Size")
    said = f"Individual Secrets are limited to 1MiB in size [{odd.label}]."
    assert score(MIXED, [reply(f"{said}\n\n{DECLINE}{PRICE.question}", odd)], corpus).success


def test_two_quotes_without_end_punctuation_are_two_claims(corpus):
    text = "limited to 1MiB in size [secret.md | Secrets | 0] Liveness probes do not wait [probes.md | Probes | 0]"
    assert score(COMPOUND, [reply(text, "secret.md", "probes.md")], corpus).success
