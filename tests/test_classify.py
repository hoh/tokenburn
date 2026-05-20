"""Protect task attribution because it drives where usage appears in the UI."""

from tokenburn.classify import classify_task


def test_classifies_from_prompt_keywords() -> None:
    """Keep obvious user intent from being lost when no tool mix exists yet."""
    assert classify_task("Fix failing pytest suite") == "debugging"
    assert classify_task("Review this pull request") == "review"
    assert classify_task("Search what DNSSEC registry lock means") == "research"


def test_classifies_from_tool_mix_when_title_is_plain() -> None:
    """Use tool behavior as a fallback when the prompt title carries little signal."""
    assert classify_task("small change", {"apply_patch": 1}) == "coding"
    assert classify_task("question", {"web_search": 1}) == "research"
    assert classify_task("") == "unknown"
