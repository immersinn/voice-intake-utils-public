# SPDX-License-Identifier: AGPL-3.0-or-later
import hashlib
import json
import uuid

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from voiceintake.tagging.prompt import (
    PROMPT_TEMPLATE,
    assign_keys,
    category_snapshot,
    echo_message,
    excerpt,
    input_sha256,
    render_messages,
    repair_request,
    split_template,
    transcript_text,
)
from voiceintake.tagging.schema import CategoryOption
from voiceintake.tagging.validator import ValidationIssue


def option(number: int, name: str, description: str = "Things about it.") -> CategoryOption:
    return CategoryOption(uuid.UUID(int=number), 1, name, "journal", description)


def test_transcript_text_joins_collapsed_segments() -> None:
    payload = {"segments": [{"text": "  hello   there\n"}, {"text": ""}, {"text": "general\tkenobi "}, {"start": 1}]}
    assert transcript_text(payload) == "hello there general kenobi"


def test_transcript_text_without_segments() -> None:
    assert transcript_text({}) == ""
    assert transcript_text({"segments": None}) == ""


def test_excerpt_cuts_at_n_chars() -> None:
    assert excerpt("abcdef", 4) == "abcd"
    assert excerpt("abc", 4) == "abc"
    assert excerpt("abc", 0) == ""


def test_keys_follow_the_given_order() -> None:
    keyed = assign_keys([option(2, "B"), option(1, "A")])
    assert [(key, category.name) for key, category in keyed] == [("C1", "B"), ("C2", "A")]


def test_snapshot_is_json_serialisable_and_in_key_order() -> None:
    snapshot = category_snapshot(assign_keys([option(1, "A", "Alpha"), option(2, "B", "Beta")]))
    assert snapshot == [
        {
            "key": "C1",
            "category_id": str(uuid.UUID(int=1)),
            "version": 1,
            "name": "A",
            "kind": "journal",
            "description": "Alpha",
        },
        {
            "key": "C2",
            "category_id": str(uuid.UUID(int=2)),
            "version": 1,
            "name": "B",
            "kind": "journal",
            "description": "Beta",
        },
    ]
    json.dumps(snapshot)


def test_split_template_parts() -> None:
    system, user = split_template(PROMPT_TEMPLATE)
    assert system.startswith("You sort personal voice notes")
    assert "{categories}" in system
    assert user.startswith("Source folder")
    assert user.endswith("{transcript}")


@pytest.mark.parametrize(
    "template",
    [
        "no markers",
        "=== USER ===\nu\n=== SYSTEM ===\ns",
        "=== SYSTEM ===\ns",
        "stray text\n=== SYSTEM ===\ns\n=== USER ===\nu",
        "=== SYSTEM ===\ns\n=== USER ===\nu\n=== USER ===\nu",
    ],
)
def test_split_template_rejects_bad_templates(template: str) -> None:
    with pytest.raises(ValueError, match="SYSTEM"):
        split_template(template)


def render(transcript: str = "I went for a run.", folder: str | None = "ThoughtsAndSuch", n_chars: int = 2000):
    snapshot = category_snapshot(
        assign_keys([option(1, "Journal", "Daily\nnotes  and thoughts"), option(2, "Article")])
    )
    return render_messages(PROMPT_TEMPLATE, n_chars, snapshot, folder, transcript)


def test_render_messages_system_and_user() -> None:
    system, user = render()
    assert isinstance(system, SystemMessage)
    assert isinstance(user, HumanMessage)
    assert "C1: Journal (journal) — Daily notes and thoughts" in system.text
    assert "C2: Article (journal) — Things about it." in system.text
    assert "first 2000 characters" in system.text
    assert "weak hint" in system.text
    assert "Source folder (weak hint only): ThoughtsAndSuch" in user.text
    assert user.text.endswith("Transcript:\nI went for a run.")
    for message in (system, user):
        assert not any(f"{{{name}}}" in message.text for name in ("n_chars", "categories", "folder_hint", "transcript"))


def test_render_messages_without_folder_hint() -> None:
    assert "Source folder (weak hint only): unknown" in render(folder=None)[1].text
    assert "Source folder (weak hint only): unknown" in render(folder="  ")[1].text


def test_render_messages_cuts_the_transcript() -> None:
    assert render("abcdefghij", n_chars=4)[1].text.endswith("Transcript:\nabcd")
    assert "first 4 characters" in render("abcdefghij", n_chars=4)[0].text


def test_text_inserted_for_one_placeholder_is_not_filled_again() -> None:
    user = render("look: {categories} and {folder_hint}")[1]
    assert user.text.endswith("Transcript:\nlook: {categories} and {folder_hint}")


def test_render_is_a_pure_function_of_its_inputs() -> None:
    assert [m.text for m in render()] == [m.text for m in render()]
    assert [m.text for m in render()] != [m.text for m in render("something else")]


def test_input_sha256_is_over_role_and_content_pairs() -> None:
    messages = render()
    expected = json.dumps(
        [{"role": "system", "content": messages[0].text}, {"role": "user", "content": messages[1].text}],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert input_sha256(messages) == hashlib.sha256(expected.encode("utf-8")).hexdigest()
    assert len(input_sha256(messages)) == 64


def test_input_sha256_changes_with_the_messages() -> None:
    first = input_sha256(render())
    assert first == input_sha256(render())
    assert first != input_sha256(render("another transcript"))
    assert first != input_sha256(render(folder="Other"))
    assert first != input_sha256([*render(), AIMessage(content="x")])
    assert input_sha256([AIMessage(content="x")]) != input_sha256([HumanMessage(content="x")])


def test_repair_request_lists_code_message_and_options() -> None:
    text = repair_request(
        [
            ValidationIssue("unknown_key", "unknown category key C7; valid keys are C1, C2", ("C1", "C2")),
            ValidationIssue("empty_rationale", "rationale is empty"),
        ]
    )
    assert "1. unknown_key: unknown category key C7; valid keys are C1, C2" in text
    assert "Valid options: C1, C2" in text
    assert "2. empty_rationale: rationale is empty" in text
    assert text.count("Valid options") == 1
    assert "corrected answer" in text


def test_echo_message_is_a_plain_assistant_message() -> None:
    echoed = echo_message(
        AIMessage(content='{"a": 1}', usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2})
    )
    assert echoed.text == '{"a": 1}'
    assert not echoed.usage_metadata
    assert echo_message(AIMessage(content="")).text == "(empty answer)"
