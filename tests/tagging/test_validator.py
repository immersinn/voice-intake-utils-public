# SPDX-License-Identifier: AGPL-3.0-or-later
import pytest
from pydantic import BaseModel

from tagging.fake_llm import classification
from voiceintake.tagging.schema import classification_model
from voiceintake.tagging.validator import ValidationIssue, describe_parsing_error, validate

KEYS = ["C1", "C2", "C3"]
EXISTING = {"journal", "article", "old idea"}
RESERVED = ["other", "misc"]
GOOD_NEW = {"name": "Home Renovation", "kind": "project", "description": "Work on the house.", "rationale": "No fit."}


def parse(answer: dict) -> BaseModel:
    return classification_model(KEYS).model_validate(answer)


def check(answer: dict) -> list[ValidationIssue]:
    return validate(parse(answer), None, KEYS, EXISTING, RESERVED)


def codes(answer: dict) -> list[str]:
    return [issue.code for issue in check(answer)]


def test_a_valid_answer_has_no_issues() -> None:
    assert check(classification("C1", 0.91, alternatives=[("C2", 0.4), ("C3", 0.4)])) == []
    assert check(classification("C1", 0.5, new_category=GOOD_NEW)) == []
    assert check(classification("C1", 1.0, alternatives=[("C2", 0.0)])) == []


def test_schema_error_from_a_parsing_error() -> None:
    error = None
    try:
        classification_model(KEYS).model_validate({"rationale": "r"})
    except Exception as exc:  # noqa: BLE001 -- keep the pydantic error to feed the validator
        error = exc
    issues = validate(None, error, KEYS, EXISTING, RESERVED)
    assert [i.code for i in issues] == ["schema_error"]
    assert "best_existing" in issues[0].message


def test_schema_error_without_output() -> None:
    assert [i.code for i in validate(None, None, KEYS, EXISTING, RESERVED)] == ["schema_error"]


class Wrapped(Exception):
    pass


def _wrapped_validation_error() -> Wrapped:
    answer = {"best_existing": {"key": "C1", "confidence": "secret words"}, "rationale": "r"}
    try:
        classification_model(KEYS).model_validate(answer)
    except Exception as inner:
        wrapper = Wrapped("Failed to parse: secret words")
        wrapper.__cause__ = inner
        return wrapper
    raise AssertionError("unreachable")


def test_parsing_error_descriptions_do_not_quote_the_output() -> None:
    described = describe_parsing_error(_wrapped_validation_error())
    assert "best_existing.confidence" in described
    assert "secret" not in described
    assert "line 1" in describe_parsing_error(_json_error())
    assert describe_parsing_error(RuntimeError("secret words")) == "output could not be parsed (RuntimeError)"


def _json_error() -> Exception:
    import json

    try:
        json.loads("{nope")
    except json.JSONDecodeError as exc:
        wrapper = ValueError("wrapped")
        wrapper.__cause__ = exc
        return wrapper
    raise AssertionError("unreachable")


def test_unknown_key_message_and_options() -> None:
    (issue,) = check(classification("C7", 0.9))
    assert issue.code == "unknown_key"
    assert issue.message == "unknown category key C7; valid keys are C1, C2, C3"
    assert issue.options == ("C1", "C2", "C3")


def test_unknown_key_in_an_alternative() -> None:
    assert codes(classification("C1", 0.9, alternatives=[("C9", 0.1)])) == ["unknown_key"]


def test_the_same_unknown_key_is_reported_once() -> None:
    assert codes(classification("C7", 0.9, alternatives=[("C7", 0.1)])).count("unknown_key") == 1


def test_duplicate_alternative_repeating_the_best() -> None:
    (issue,) = check(classification("C1", 0.9, alternatives=[("C1", 0.5)]))
    assert issue.code == "duplicate_alternative"
    assert "repeats best_existing" in issue.message
    assert issue.options == ("C2", "C3")


def test_duplicate_alternative_listed_twice() -> None:
    (issue,) = check(classification("C1", 0.9, alternatives=[("C2", 0.5), ("C2", 0.4)]))
    assert issue.code == "duplicate_alternative"
    assert "listed more than once" in issue.message


@pytest.mark.parametrize("value", [1.2, -0.1, float("nan")])
def test_confidence_range_for_the_best(value: float) -> None:
    (issue,) = check(classification("C1", value))
    assert issue.code == "confidence_range"
    assert "C1" in issue.message


def test_confidence_range_for_an_alternative() -> None:
    assert codes(classification("C1", 0.9, alternatives=[("C2", -0.2)])) == ["confidence_range"]


def test_confidence_order() -> None:
    (issue,) = check(classification("C1", 0.4, alternatives=[("C2", 0.7)]))
    assert issue.code == "confidence_order"
    assert issue.options == ("at most 0.4",)
    assert check(classification("C1", 0.4, alternatives=[("C2", 0.4)])) == []


@pytest.mark.parametrize("rationale", ["", "   \n"])
def test_empty_rationale(rationale: str) -> None:
    assert codes(classification("C1", 0.9, rationale=rationale)) == ["empty_rationale"]


def new(**over: str) -> dict:
    return classification("C1", 0.5, new_category={**GOOD_NEW, **over})


def test_reserved_name_asks_for_a_specific_name_or_none() -> None:
    (issue,) = check(new(name="Other"))
    assert issue.code == "reserved_name"
    assert "specific category name or no new category" in issue.message
    assert issue.options == ("a specific category name", "no new category")
    assert codes(new(name="  MISC ")) == ["reserved_name"]


def test_duplicate_name_is_case_insensitive_and_covers_inactive() -> None:
    assert codes(new(name="journal")) == ["duplicate_name"]
    assert codes(new(name="Old Idea")) == ["duplicate_name"]


def test_invalid_kind() -> None:
    (issue,) = check(new(kind="poem"))
    assert issue.code == "invalid_kind"
    assert issue.options == ("journal", "article", "project")
    assert codes(new(kind="Project")) == ["invalid_kind"]


@pytest.mark.parametrize("description", ["", "  "])
def test_empty_description(description: str) -> None:
    assert codes(new(description=description)) == ["empty_description"]


def test_name_length_limit() -> None:
    assert codes(new(name="x" * 60)) == []
    (issue,) = check(new(name="x" * 61))
    assert issue.code == "name_too_long"
    assert "61" in issue.message


def test_empty_name_breaks_the_schema_rule() -> None:
    assert codes(new(name="  ")) == ["schema_error"]


def test_every_failing_rule_is_reported() -> None:
    answer = classification(
        "C7",
        1.4,
        alternatives=[("C7", 0.2)],
        rationale="",
        new_category={"name": "Other", "kind": "poem", "description": "", "rationale": ""},
    )
    assert codes(answer) == [
        "unknown_key",
        "duplicate_alternative",
        "confidence_range",
        "empty_rationale",
        "reserved_name",
        "invalid_kind",
        "empty_description",
    ]


def test_long_model_text_is_clipped_in_messages() -> None:
    (issue,) = check(classification("C" + "9" * 500, 0.9))
    assert len(issue.message) < 200


def test_issue_to_dict() -> None:
    assert ValidationIssue("unknown_key", "m", ("C1",)).to_dict() == {
        "code": "unknown_key",
        "message": "m",
        "options": ["C1"],
    }
