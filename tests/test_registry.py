"""Registries build components by name and reject unknown names."""

import pytest

from contextly.registry import Registry, UnknownComponent


def test_registry_builds_by_case_insensitive_name():
    registry: Registry[str] = Registry("widget")
    registry.register("Plain", lambda suffix: f"plain-{suffix}")
    assert registry.build(" plain ", "x") == "plain-x"
    assert "PLAIN" in registry
    assert registry.names() == ["plain"]


def test_unknown_name_lists_known_names():
    registry: Registry[str] = Registry("widget")
    registry.register("a", lambda: "a")
    with pytest.raises(UnknownComponent, match=r"unknown widget 'b'\. Known: a"):
        registry.build("b")


def test_unregister_removes_a_builder():
    registry: Registry[str] = Registry("widget")
    registry.register("a", lambda: "a")
    registry.unregister("a")
    assert "a" not in registry
