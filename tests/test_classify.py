from tokenburn.classify import classify_task


def test_classifies_from_prompt_keywords() -> None:
    assert classify_task("Fix failing pytest suite") == "debugging"
    assert classify_task("Review this pull request") == "review"
    assert classify_task("Search what DNSSEC registry lock means") == "research"


def test_classifies_from_tool_mix_when_title_is_plain() -> None:
    assert classify_task("small change", {"apply_patch": 1}) == "coding"
    assert classify_task("question", {"web_search": 1}) == "research"
    assert classify_task("") == "unknown"

