"""Prompts are versioned files addressed as name@version."""

import pytest

from contextly.generation.generator import NO_INFORMATION
from contextly.prompts import UnknownPrompt, available_versions, load_prompt, prompt_names


def test_answer_prompt_keeps_the_refusal_and_citation_rules():
    prompt = load_prompt("answer@v1")
    assert prompt.id == "answer@v1"
    assert NO_INFORMATION in prompt.system
    assert "[source | section_path | chunk_index]" in prompt.system
    rendered = prompt.render_user(context="CTX", question="Q?")
    assert "CTX" in rendered and "Q?" in rendered


def test_bare_name_resolves_to_the_latest_version():
    latest = available_versions("answer")[-1]
    assert load_prompt("answer").version == latest


def test_fingerprint_is_stable_and_short():
    assert load_prompt("answer@v1").fingerprint == load_prompt("answer@v1").fingerprint
    assert len(load_prompt("answer@v1").fingerprint) == 12


def test_unknown_prompt_or_version_raises():
    with pytest.raises(UnknownPrompt):
        load_prompt("missing@v1")
    with pytest.raises(UnknownPrompt):
        load_prompt("answer@v999")


def test_every_shipped_prompt_loads():
    for name in prompt_names():
        for version in available_versions(name):
            assert load_prompt(f"{name}@{version}").system.strip()
