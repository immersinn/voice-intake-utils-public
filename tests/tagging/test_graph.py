# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import logging
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

import anthropic
import httpx2
import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.exceptions import (
    ModelAPIError,
    ModelAuthenticationError,
    ModelConnectionError,
    ModelInvalidRequestError,
    ModelNotFoundError,
    ModelPermissionDeniedError,
    ModelRateLimitError,
    ModelRefusalError,
    ModelTimeoutError,
)
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import voiceintake.tagging.graph as graph_module
from tagging.fake_llm import (
    Reply,
    ScriptedChatModel,
    Step,
    auth_rejected,
    classification,
    connection_error,
    rate_limited,
    server_error,
    timeout,
)
from voiceintake.tagging.errors import InvalidOutput, LlmAuthError, LlmUnavailable
from voiceintake.tagging.graph import Classifier, ClassifierInput, build_classifier, is_auth_error, is_transient
from voiceintake.tagging.prompt import input_sha256, render_messages
from voiceintake.tagging.schema import CategoryOption

JOURNAL, ARTICLE, VOICEINTAKE = (
    CategoryOption(uuid.UUID(int=1), 2, "Journal", "journal", "Daily notes."),
    CategoryOption(uuid.UUID(int=2), 1, "Article", "article", "Drafts and ideas for articles."),
    CategoryOption(uuid.UUID(int=3), 1, "VoiceIntake", "project", "This project."),
)
TRANSCRIPT = "I had a long day at work and wrote down some thoughts about my secret plan for the weekend."
NEW_CATEGORY = {
    "name": "Home Renovation",
    "kind": "project",
    "description": "Work on the house.",
    "rationale": "No fit.",
}
VALID = classification("C1", 0.91, alternatives=[("C2", 0.4)])
UNKNOWN_KEY = classification("C7", 0.9)


def make_input(**over: Any) -> ClassifierInput:
    values: dict[str, Any] = {
        "transcript_text": TRANSCRIPT,
        "folder_hint": "ThoughtsAndSuch",
        "categories": [JOURNAL, ARTICLE, VOICEINTAKE],
        "existing_names": {"journal", "article", "voiceintake", "old idea"},
        "reserved_names": ["other", "misc"],
        "n_chars": 2000,
        "provider": "anthropic",
        "model": "claude-haiku-5-5",
    }
    return ClassifierInput(**{**values, **over})


def make_classifier(script: Sequence[Step], **over: Any) -> tuple[Classifier, ScriptedChatModel]:
    llm = ScriptedChatModel(script)
    options: dict[str, Any] = {
        "max_repairs": 2,
        "transport_retries": 3,
        "t_high": 0.8,
        "retry_initial_interval": 0.001,
        "retry_jitter": False,
    }
    return build_classifier(llm, **{**options, **over}), llm


def run(script: Sequence[Step], inp: ClassifierInput | None = None, **over: Any):
    classifier, llm = make_classifier(script, **over)
    return classifier.run(inp or make_input()), llm


def test_confident_match() -> None:
    result, llm = run([VALID])
    assert result.best_category_id == JOURNAL.id
    assert result.best_category_version == 2
    assert result.confidence == 0.91
    assert result.alternatives == [{"category_id": str(ARTICLE.id), "category_version": 1, "confidence": 0.4}]
    assert result.proposed_category is None
    assert result.rationale == "The note is about this topic."
    assert result.bucket == "high"
    assert result.repair_attempts == 0
    assert result.validation_log == []
    assert (result.input_tokens, result.output_tokens) == (100, 20)
    assert len(llm.calls) == 1


def test_weak_fit_is_low() -> None:
    result, _ = run([classification("C2", 0.30)])
    assert result.best_category_id == ARTICLE.id
    assert result.confidence == 0.30
    assert result.bucket == "low"
    assert run([classification("C1", 0.80)])[0].bucket == "high"  # the threshold itself is high


def test_new_category_proposal_goes_to_bucket_new() -> None:
    result, _ = run([classification("C3", 0.55, new_category={**NEW_CATEGORY, "name": "  Home Renovation "})])
    assert result.bucket == "new"
    assert result.proposed_category == NEW_CATEGORY
    assert result.best_category_id == VOICEINTAKE.id  # the best existing category is kept beside the proposal


def test_new_category_with_high_confidence_warns_but_is_not_repaired(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="voiceintake.tagging.graph"):
        result, llm = run([classification("C1", 0.95, new_category=NEW_CATEGORY)])
    assert result.bucket == "new"
    assert result.repair_attempts == 0
    assert len(llm.calls) == 1
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "0.95" in warnings[0].getMessage()
    assert "Home Renovation" not in warnings[0].getMessage()


def test_unknown_key_is_repaired_on_the_second_call() -> None:
    result, llm = run([UNKNOWN_KEY, VALID])
    assert result.repair_attempts == 1
    assert result.best_category_id == JOURNAL.id
    assert len(llm.calls) == 2
    assert [entry["attempt"] for entry in result.validation_log] == [0]
    (error,) = result.validation_log[0]["errors"]
    assert error["code"] == "unknown_key"
    assert error["message"] == "unknown category key C7; valid keys are C1, C2, C3"

    first, second = llm.calls
    assert len(first) == 2
    assert len(second) == 4
    assert second[:2] == first  # same conversation, nothing rewritten
    assert second[2].type == "ai"
    assert "C7" in second[2].text  # the model's previous output
    assert second[3].type == "human"
    assert "unknown_key" in second[3].text
    assert "unknown category key C7; valid keys are C1, C2, C3" in second[3].text
    assert "Valid options: C1, C2, C3" in second[3].text
    assert "corrected answer" in second[3].text


def test_unparseable_output_is_a_schema_error_then_repaired() -> None:
    result, llm = run(["I think it is a journal entry.", {"rationale": "no best"}, VALID])
    assert result.repair_attempts == 2
    assert [e["errors"][0]["code"] for e in result.validation_log] == ["schema_error", "schema_error"]
    assert "not valid JSON" in result.validation_log[0]["errors"][0]["message"]
    assert "best_existing" in result.validation_log[1]["errors"][0]["message"]
    assert "journal entry" not in str(result.validation_log)  # the model output is not copied into the log
    assert len(llm.calls) == 3


def test_other_proposed_then_repaired() -> None:
    result, llm = run(
        [classification("C1", 0.5, new_category={**NEW_CATEGORY, "name": "Other"}), classification("C1", 0.5)]
    )
    assert result.repair_attempts == 1
    assert result.bucket == "low"
    assert result.proposed_category is None
    repair = llm.calls[1][3].text
    assert "reserved_name" in repair
    assert "specific category name or no new category" in repair
    assert result.validation_log[0]["errors"][0]["code"] == "reserved_name"


def test_duplicate_name_proposed_then_repaired() -> None:
    answer = classification("C1", 0.5, new_category={**NEW_CATEGORY, "name": "old idea"})  # inactive category
    result, llm = run([answer, classification("C1", 0.5, new_category=NEW_CATEGORY)])
    assert result.repair_attempts == 1
    assert result.proposed_category == NEW_CATEGORY
    assert "duplicate_name" in llm.calls[1][3].text


def test_still_invalid_after_max_repairs_fails_with_the_full_log() -> None:
    classifier, llm = make_classifier([UNKNOWN_KEY, UNKNOWN_KEY, classification("C8", 0.9)])
    with pytest.raises(InvalidOutput) as caught:
        classifier.run(make_input())
    failure = caught.value
    assert failure.repair_attempts == 2
    assert len(llm.calls) == 3  # TAG_MAX_REPAIRS + 1
    assert [entry["attempt"] for entry in failure.validation_log] == [0, 1, 2]
    assert "C8" in failure.validation_log[2]["errors"][0]["message"]
    assert (failure.input_tokens, failure.output_tokens) == (300, 60)
    assert len(failure.input_sha256) == 64
    assert "unknown_key" in str(failure)
    assert failure.error_code == "invalid_output"


def test_no_repairs_allowed_fails_after_one_call() -> None:
    classifier, llm = make_classifier([UNKNOWN_KEY], max_repairs=0)
    with pytest.raises(InvalidOutput) as caught:
        classifier.run(make_input())
    assert caught.value.repair_attempts == 0
    assert len(llm.calls) == 1


def test_many_repairs_fit_in_the_graph() -> None:
    result, llm = run([UNKNOWN_KEY] * 9 + [VALID], max_repairs=9)
    assert result.repair_attempts == 9
    assert len(llm.calls) == 10


def test_rate_limited_during_a_repair_leaves_repair_attempts_alone() -> None:
    result, llm = run([UNKNOWN_KEY, rate_limited(), VALID])
    assert result.repair_attempts == 1
    assert result.best_category_id == JOURNAL.id
    assert len(llm.calls) == 3
    assert llm.calls[1] == llm.calls[2]  # the retry sends the repair request again, unchanged
    assert len(llm.calls[2]) == 4
    assert [entry["attempt"] for entry in result.validation_log] == [0]


def test_rate_limited_then_success() -> None:
    result, llm = run([rate_limited(), VALID])
    assert result.repair_attempts == 0
    assert result.validation_log == []
    assert len(llm.calls) == 2
    assert (result.input_tokens, result.output_tokens) == (100, 20)  # the failed attempt used no tokens


@pytest.mark.parametrize("error", [server_error(), server_error(503), timeout(), connection_error()], ids=repr)
def test_other_transport_failures_are_retried(error: Exception) -> None:
    result, llm = run([error, error, VALID])
    assert result.bucket == "high"
    assert len(llm.calls) == 3


def test_transport_retries_do_not_use_up_repairs() -> None:
    # 3 transport failures (the whole retry budget) before each of 3 answers: the repair budget is untouched
    def burst() -> list[Step]:
        return [rate_limited(), rate_limited(), rate_limited()]

    script: list[Step] = [*burst(), UNKNOWN_KEY, *burst(), UNKNOWN_KEY, *burst(), VALID]
    result, llm = run(script)
    assert result.repair_attempts == 2
    assert len(llm.calls) == 12


def test_auth_error_fails_on_the_first_call() -> None:
    classifier, llm = make_classifier([auth_rejected(), VALID])
    with pytest.raises(LlmAuthError) as caught:
        classifier.run(make_input())
    assert len(llm.calls) == 1
    assert caught.value.error_code == "auth_error"
    assert "x-api-key" not in str(caught.value)


def test_forbidden_also_fails_on_the_first_call() -> None:
    classifier, llm = make_classifier([auth_rejected(403), VALID])
    with pytest.raises(LlmAuthError):
        classifier.run(make_input())
    assert len(llm.calls) == 1


def _reworded_missing_key() -> TypeError:
    # what langchain-anthropic raises: its own text, with the Anthropic client's error as the cause
    error = TypeError("Anthropic authentication failed: no API key or authorization credentials were provided.")
    error.__cause__ = TypeError('"Could not resolve authentication method. Expected one of api_key, auth_token"')
    return error


@pytest.mark.parametrize(
    "missing",
    [
        TypeError('"Could not resolve authentication method. Expected one of api_key, auth_token"'),
        _reworded_missing_key(),
    ],
    ids=["anthropic_client", "langchain_anthropic"],
)
def test_a_missing_api_key_is_an_auth_error(missing: TypeError) -> None:
    classifier, llm = make_classifier([missing, VALID])
    with pytest.raises(LlmAuthError):
        classifier.run(make_input())
    assert len(llm.calls) == 1


def test_other_type_errors_are_not_auth_errors() -> None:
    assert not is_auth_error(TypeError("unsupported operand"))
    assert not is_transient(TypeError("unsupported operand"))


def test_auth_error_during_a_repair_also_stops_at_once() -> None:
    classifier, llm = make_classifier([UNKNOWN_KEY, auth_rejected(), VALID])
    with pytest.raises(LlmAuthError):
        classifier.run(make_input())
    assert len(llm.calls) == 2


def test_exhausted_transport_retries_raise_llm_unavailable() -> None:
    classifier, llm = make_classifier([rate_limited()] * 4 + [VALID])
    with pytest.raises(LlmUnavailable) as caught:
        classifier.run(make_input())
    assert len(llm.calls) == 4  # LLM_TRANSPORT_RETRIES + 1
    assert caught.value.error_code == "llm_unavailable"
    assert "RateLimitError" in str(caught.value)
    assert "429" in str(caught.value)
    assert isinstance(caught.value.__cause__, Exception)


def test_a_transport_failure_after_completed_calls_carries_their_tokens() -> None:
    """The first call (invalid) and its repair attempt were paid for; the repair call then hits a 529 until the
    transport retries run out. The exception still says what was spent."""
    first = Reply(UNKNOWN_KEY, input_tokens=120, output_tokens=30)
    classifier, llm = make_classifier([first, *[server_error(529)] * 4, VALID])
    with pytest.raises(LlmUnavailable) as caught:
        classifier.run(make_input())
    assert len(llm.calls) == 5  # one completed call, then LLM_TRANSPORT_RETRIES + 1 failed attempts
    assert (caught.value.input_tokens, caught.value.output_tokens) == (120, 30)


def test_a_transport_failure_before_any_completed_call_carries_no_tokens() -> None:
    classifier, _ = make_classifier([rate_limited()] * 4)
    with pytest.raises(LlmUnavailable) as caught:
        classifier.run(make_input())
    assert (caught.value.input_tokens, caught.value.output_tokens) == (0, 0)


def test_an_auth_error_after_completed_calls_carries_their_tokens() -> None:
    classifier, llm = make_classifier(
        [
            Reply(UNKNOWN_KEY, input_tokens=120, output_tokens=30),
            Reply(UNKNOWN_KEY, input_tokens=150, output_tokens=25),
            auth_rejected(403),
            VALID,
        ]
    )
    with pytest.raises(LlmAuthError) as caught:
        classifier.run(make_input())
    assert len(llm.calls) == 3
    assert (caught.value.input_tokens, caught.value.output_tokens) == (270, 55)  # summed over both completed calls
    assert LlmAuthError("no key").input_tokens == 0  # raised outside the graph, nothing was spent


def test_exhausted_retries_without_a_status_code() -> None:
    classifier, llm = make_classifier([timeout()] * 2, transport_retries=1)
    with pytest.raises(LlmUnavailable) as caught:
        classifier.run(make_input())
    assert len(llm.calls) == 2
    assert "AnthropicTimeoutError" in str(caught.value)
    assert "HTTP" not in str(caught.value)


def test_no_retries_configured() -> None:
    classifier, llm = make_classifier([rate_limited(), VALID], transport_retries=0)
    with pytest.raises(LlmUnavailable):
        classifier.run(make_input())
    assert len(llm.calls) == 1


def test_other_provider_errors_propagate_unchanged() -> None:
    boom = ValueError("bad request")
    classifier, llm = make_classifier([boom, VALID])
    with pytest.raises(ValueError, match="bad request"):
        classifier.run(make_input())
    assert len(llm.calls) == 1


def test_an_error_with_only_a_status_code_is_classified() -> None:
    class Gateway(Exception):
        status_code = 502

    class Denied(Exception):
        status_code = 403

    assert is_transient(Gateway())
    assert not is_transient(Denied())
    assert is_auth_error(Denied())
    assert not is_auth_error(Gateway())
    assert is_transient(TimeoutError())
    assert is_transient(ConnectionError())
    assert not is_transient(ValueError())
    result, llm = run([Gateway(), VALID])
    assert result.bucket == "high"
    assert len(llm.calls) == 2


def test_langchain_model_errors_are_classified_for_any_provider() -> None:
    assert is_transient(ModelRateLimitError())
    assert is_transient(ModelAPIError())
    assert is_transient(ModelConnectionError())
    assert is_transient(ModelTimeoutError())
    assert not is_transient(ModelInvalidRequestError())
    assert not is_transient(ModelRefusalError())
    assert is_auth_error(ModelAuthenticationError())
    assert is_auth_error(ModelPermissionDeniedError())
    assert not is_transient(ModelAuthenticationError())
    assert not is_auth_error(ModelRateLimitError())
    result, llm = run([ModelRateLimitError(), ModelConnectionError(), VALID])
    assert result.bucket == "high"
    assert len(llm.calls) == 3
    classifier, llm = make_classifier([ModelAuthenticationError(), VALID])
    with pytest.raises(LlmAuthError):
        classifier.run(make_input())
    assert len(llm.calls) == 1


@pytest.mark.parametrize(
    ("error", "langchain_class", "transient", "auth"),
    [
        (rate_limited(), ModelRateLimitError, True, False),
        (server_error(), ModelAPIError, True, False),
        (server_error(529), ModelAPIError, True, False),
        (timeout(), ModelTimeoutError, True, False),
        (connection_error(), ModelConnectionError, True, False),
        (auth_rejected(), ModelAuthenticationError, False, True),
        (auth_rejected(403), ModelPermissionDeniedError, False, True),
    ],
    ids=repr,
)
def test_the_fakes_raise_what_chat_anthropic_raises(
    error: Exception, langchain_class: type[Exception], transient: bool, auth: bool
) -> None:
    # the classifier reads the langchain classification only, never the Anthropic SDK class of the same error
    assert isinstance(error, langchain_class)
    assert is_transient(error) is transient
    assert is_auth_error(error) is auth


def test_input_hash_is_rebuilt_from_the_stored_classifier_version() -> None:
    inp = make_input(transcript_text=TRANSCRIPT * 40, n_chars=500)
    result, llm = run([VALID], inp)
    rebuilt = render_messages(
        result.prompt_template, result.n_chars, result.category_snapshot, inp.folder_hint, TRANSCRIPT * 40
    )
    assert input_sha256(rebuilt) == result.input_sha256
    assert input_sha256(llm.calls[0]) == result.input_sha256
    assert TRANSCRIPT not in result.input_sha256  # a hash, no text


def test_input_hash_is_that_of_the_first_call_not_a_repair() -> None:
    inp = make_input()
    result, llm = run([UNKNOWN_KEY, VALID], inp)
    first, repair = llm.calls
    assert result.input_sha256 == input_sha256(first)
    assert result.input_sha256 != input_sha256(repair)
    rebuilt = render_messages(
        result.prompt_template, result.n_chars, result.category_snapshot, inp.folder_hint, TRANSCRIPT
    )
    assert input_sha256(rebuilt) == result.input_sha256


def test_the_prompt_the_model_sees() -> None:
    _, llm = run([VALID])
    system, user = llm.calls[0]
    assert "C1: Journal (journal) — Daily notes." in system.text
    assert "C3: VoiceIntake (project) — This project." in system.text
    assert str(JOURNAL.id) not in system.text  # no UUIDs go to the model
    assert "Source folder (weak hint only): ThoughtsAndSuch" in user.text
    assert user.text.endswith(TRANSCRIPT)
    schema = llm.schemas[0].model_json_schema()
    assert schema["$defs"]["CategoryChoice"]["properties"]["key"]["enum"] == ["C1", "C2", "C3"]


def test_categories_get_one_canonical_order_whatever_the_input_order() -> None:
    forward, _ = run([VALID], make_input(categories=[JOURNAL, ARTICLE, VOICEINTAKE]))
    backward, llm = run([VALID], make_input(categories=[VOICEINTAKE, JOURNAL, ARTICLE]))
    assert backward.fingerprint == forward.fingerprint
    assert backward.category_snapshot == forward.category_snapshot
    assert backward.input_sha256 == forward.input_sha256
    assert backward.best_category_id == JOURNAL.id  # C1 is the same category both times


def test_result_carries_the_classifier_version_inputs() -> None:
    result, _ = run([VALID])
    assert (result.provider, result.model, result.schema_version, result.n_chars) == (
        "anthropic",
        "claude-haiku-5-5",
        1,
        2000,
    )
    assert [c["category_id"] for c in result.category_snapshot] == [str(c.id) for c in (JOURNAL, ARTICLE, VOICEINTAKE)]
    assert result.category_snapshot[0]["version"] == 2
    assert len(result.fingerprint) == 64
    assert replace(make_input(), model="other-model") != make_input()
    assert run([VALID], make_input(model="other-model"))[0].fingerprint != result.fingerprint


def test_usage_is_summed_over_every_call() -> None:
    result, _ = run([Reply(UNKNOWN_KEY, 110, 30), Reply(VALID, 150, 25)])
    assert (result.input_tokens, result.output_tokens) == (260, 55)


def test_missing_usage_counts_as_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    classifier, llm = make_classifier([VALID])
    answer = llm._answer  # noqa: SLF001 -- wrap the double to strip usage from its raw message

    def without_usage(schema: Any, messages: Any) -> dict[str, Any]:
        out = answer(schema, messages)
        out["raw"].usage_metadata = None
        return out

    monkeypatch.setattr(llm, "_answer", without_usage)
    result = classifier.run(make_input())
    assert (result.input_tokens, result.output_tokens) == (0, 0)


def test_empty_model_output_is_echoed_as_a_placeholder() -> None:
    result, llm = run(["", VALID])
    assert result.repair_attempts == 1
    assert llm.calls[1][2].text == "(empty answer)"


def test_a_classifier_is_reusable() -> None:
    classifier, llm = make_classifier([VALID, UNKNOWN_KEY, VALID])
    first = classifier.run(make_input())
    second = classifier.run(make_input(transcript_text="Something about articles."))
    assert first.repair_attempts == 0
    assert second.repair_attempts == 1
    assert len(llm.calls) == 3


def test_one_classifier_serves_several_threads() -> None:
    classifier, llm = make_classifier([VALID] * 8)
    inputs = [make_input(transcript_text=f"note number {n}") for n in range(8)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(classifier.run, inputs))
    assert {r.best_category_id for r in results} == {JOURNAL.id}
    assert len(llm.calls) == 8
    assert len({r.input_sha256 for r in results}) == 8  # each run hashed its own transcript


def test_no_categories_is_an_error() -> None:
    classifier, llm = make_classifier([VALID])
    with pytest.raises(ValueError, match="at least one"):
        classifier.run(make_input(categories=[]))
    assert llm.calls == []


class RepairCounter:
    def __init__(self) -> None:
        self.calls: list[tuple[int, dict[str, str] | None]] = []

    def add(self, amount: int, attributes: dict[str, str] | None = None) -> None:
        self.calls.append((amount, attributes))


def test_telemetry_spans_and_repair_metric(monkeypatch: pytest.MonkeyPatch) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    counter = RepairCounter()
    monkeypatch.setattr(graph_module, "get_tracer", lambda name: provider.get_tracer(name))
    monkeypatch.setattr(graph_module, "tagging_repairs", counter)

    unknown_and_empty = classification("C7", 0.9, rationale="")
    run([unknown_and_empty, VALID])

    spans = exporter.get_finished_spans()
    assert [s.name for s in spans] == ["tagging.validate", "tagging.repair", "tagging.validate"]
    first, repair, second = (dict(s.attributes or {}) for s in spans)
    assert first == {"vi.attempt": 0, "vi.valid": False, "vi.error_code": ("empty_rationale", "unknown_key")}
    assert repair == {"vi.attempt": 1, "vi.error_code": ("empty_rationale", "unknown_key")}
    assert second == {"vi.attempt": 1, "vi.valid": True}
    assert counter.calls == [(1, {"error_code": "unknown_key"}), (1, {"error_code": "empty_rationale"})]


def test_a_valid_first_answer_makes_no_repair_span_or_metric(monkeypatch: pytest.MonkeyPatch) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    counter = RepairCounter()
    monkeypatch.setattr(graph_module, "get_tracer", lambda name: provider.get_tracer(name))
    monkeypatch.setattr(graph_module, "tagging_repairs", counter)
    run([VALID])
    assert [s.name for s in exporter.get_finished_spans()] == ["tagging.validate"]
    assert counter.calls == []


def test_no_transcript_text_in_logs_or_spans(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(graph_module, "get_tracer", lambda name: provider.get_tracer(name))
    with caplog.at_level(logging.DEBUG):
        run([rate_limited(), UNKNOWN_KEY, classification("C1", 0.95, new_category=NEW_CATEGORY)])
    everything = " ".join(r.getMessage() for r in caplog.records) + " ".join(
        str(s.attributes) for s in exporter.get_finished_spans()
    )
    assert "secret plan" not in everything
    assert "long day at work" not in everything


# --- the real langchain-anthropic structured-output chain, over a mock HTTP transport (no network) -----------------


def anthropic_answer(answer: dict[str, Any]) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "content": [{"type": "text", "text": json.dumps(answer)}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 50, "output_tokens": 10},
        },
    )


def anthropic_error(status: int, kind: str) -> httpx2.Response:
    return httpx2.Response(status, json={"type": "error", "error": {"type": kind, "message": "test"}})


def real_chat(handler: Callable[[httpx2.Request], httpx2.Response]) -> ChatAnthropic:
    """The chat model the worker builds, with its HTTP client swapped for a mock transport (a test-only stub: the
    application itself never touches the Anthropic SDK). `max_retries=0` leaves retrying to the graph; `max_tokens`
    must be set explicitly, because the model's default (128000) makes the SDK demand streaming."""
    chat = ChatAnthropic(model="claude-haiku-5-5", api_key="test", max_retries=0, max_tokens=1024)  # type: ignore[call-arg]
    chat._client = anthropic.Anthropic(  # noqa: SLF001 -- keep every request off the network
        api_key="test",
        base_url="http://anthropic.invalid",
        max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )
    return chat


def real_classifier(handler: Callable[[httpx2.Request], httpx2.Response]) -> Classifier:
    return build_classifier(
        real_chat(handler),
        max_repairs=2,
        transport_retries=3,
        t_high=0.8,
        retry_initial_interval=0.001,
        retry_jitter=False,
    )


# The contract the classifier relies on: `langchain-anthropic` turns every provider failure into a langchain
# `ModelError`, and `is_transient` / `is_auth_error` read only that. A real HTTP error out of the mocked transport
# must arrive classified, or the retry policy would silently stop working after a library upgrade.


@pytest.mark.parametrize(
    ("status", "kind", "langchain_class", "transient", "auth"),
    [
        (429, "rate_limit_error", ModelRateLimitError, True, False),
        (500, "api_error", ModelAPIError, True, False),
        (503, "api_error", ModelAPIError, True, False),
        (529, "overloaded_error", ModelAPIError, True, False),
        (401, "authentication_error", ModelAuthenticationError, False, True),
        (403, "permission_error", ModelPermissionDeniedError, False, True),
        (400, "invalid_request_error", ModelInvalidRequestError, False, False),
        (404, "not_found_error", ModelNotFoundError, False, False),
    ],
)
def test_real_chat_classifies_http_errors_for_the_graph(
    status: int, kind: str, langchain_class: type[Exception], transient: bool, auth: bool
) -> None:
    chat = real_chat(lambda request: anthropic_error(status, kind))
    with pytest.raises(langchain_class) as caught:
        chat.invoke("hello")
    assert is_transient(caught.value) is transient
    assert is_auth_error(caught.value) is auth


@pytest.mark.parametrize(
    ("failure", "langchain_class"),
    [(httpx2.ReadTimeout("slow"), ModelTimeoutError), (httpx2.ConnectError("down"), ModelConnectionError)],
    ids=["timeout", "connection"],
)
def test_real_chat_classifies_transport_failures_for_the_graph(
    failure: Exception, langchain_class: type[Exception]
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise failure

    with pytest.raises(langchain_class) as caught:
        real_chat(handler).invoke("hello")
    assert is_transient(caught.value)
    assert not is_auth_error(caught.value)


def test_real_chain_parses_retries_and_sends_the_enum_schema() -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return anthropic_error(429, "rate_limit_error")
        if len(requests) == 2:
            return anthropic_error(529, "overloaded_error")
        return anthropic_answer(classification("C2", 0.7))

    result = real_classifier(handler).run(make_input())
    assert result.best_category_id == ARTICLE.id
    assert (result.input_tokens, result.output_tokens) == (50, 10)
    assert result.repair_attempts == 0
    assert len(requests) == 3
    body = requests[-1]
    assert body["max_tokens"] == 1024
    assert body["output_config"]["format"]["type"] == "json_schema"
    schema = body["output_config"]["format"]["schema"]
    assert schema["$defs"]["CategoryChoice"]["properties"]["key"]["enum"] == ["C1", "C2", "C3"]
    assert "C1: Journal (journal)" in json.dumps(body["system"])
    assert [m["role"] for m in body["messages"]] == ["user"]
    assert "tool_choice" not in body


def test_real_chain_repairs_in_the_same_conversation() -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(json.loads(request.content))
        return anthropic_answer(UNKNOWN_KEY if len(requests) == 1 else VALID)

    result = real_classifier(handler).run(make_input())
    assert result.repair_attempts == 1
    assert [m["role"] for m in requests[1]["messages"]] == ["user", "assistant", "user"]
    assert "unknown category key C7; valid keys are C1, C2, C3" in json.dumps(requests[1]["messages"][-1])
    assert (result.input_tokens, result.output_tokens) == (100, 20)


def test_real_chain_401_is_one_request_and_an_auth_error() -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return anthropic_error(401, "authentication_error")

    with pytest.raises(LlmAuthError):
        real_classifier(handler).run(make_input())
    assert len(requests) == 1


def test_real_chain_403_is_one_request_and_an_auth_error() -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return anthropic_error(403, "permission_error")

    with pytest.raises(LlmAuthError):
        real_classifier(handler).run(make_input())
    assert len(requests) == 1


def test_real_chain_an_invalid_request_is_not_retried_and_propagates() -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return anthropic_error(400, "invalid_request_error")

    with pytest.raises(ModelInvalidRequestError):
        real_classifier(handler).run(make_input())
    assert len(requests) == 1


def test_real_chain_server_errors_exhaust_into_llm_unavailable() -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return anthropic_error(500, "api_error")

    with pytest.raises(LlmUnavailable):
        real_classifier(handler).run(make_input())
    assert len(requests) == 4
