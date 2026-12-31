# SPDX-License-Identifier: AGPL-3.0-or-later
"""The classifier as a LangGraph `StateGraph` (design D5a).

    build_prompt -> classify -> validate -> finalize
                       ^           |
                       |           +-> repair (at most `max_repairs`) -> classify
                       |           +-> fail_invalid_output

Prompt building, the model call, validation, repair and finalisation are nodes, so the worker, `vi tag` and the API's
re-tag action all run the same compiled graph. The graph reads no database and no file: the caller passes everything
in a `ClassifierInput` and stores the `ClassificationResult` itself. Transport retries are a LangGraph `RetryPolicy`
on `classify`, separate from the repair budget: a retry re-runs the call with the same messages and a repair adds a
turn to the conversation, so neither consumes the other's attempts.
"""

import logging
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any, TypedDict, cast

from langchain_core.exceptions import (
    ModelAuthenticationError,
    ModelError,
    ModelPermissionDeniedError,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy
from pydantic import BaseModel

from voiceintake.db.enums import Bucket
from voiceintake.metrics import tagging_repairs
from voiceintake.tagging.errors import InvalidOutput, LlmAuthError, LlmUnavailable
from voiceintake.tagging.prompt import (
    PROMPT_TEMPLATE,
    assign_keys,
    category_snapshot,
    echo_message,
    input_sha256,
    render_messages,
    repair_request,
)
from voiceintake.tagging.schema import (
    SCHEMA_VERSION,
    CategoryOption,
    Classification,
    ClassificationResult,
    classification_model,
)
from voiceintake.tagging.validator import ValidationIssue, validate
from voiceintake.tagging.versioning import fingerprint
from voiceintake.telemetry import ATTR_ERROR_CODE, get_tracer

logger = logging.getLogger(__name__)

ATTR_ATTEMPT = "vi.attempt"
ATTR_VALID = "vi.valid"
TRANSIENT_STATUS_FLOOR = 500  # HTTP 5xx; 429 is handled by value


def _status_code(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


# The provider client refuses to send a request without credentials and `langchain-anthropic` re-raises that TypeError
# with its own wording (the original is the new error's `__cause__`); match the text of either.
_MISSING_KEY_MARKERS = ("Could not resolve authentication method", "no API key or authorization credentials")


def is_auth_error(exc: BaseException) -> bool:
    """The provider rejected the credentials (401, 403), or the client had none to send.

    The chat integration classifies the rejection for us (`langchain-anthropic` raises `ModelAuthenticationError` and
    `ModelPermissionDeniedError` subclasses); an HTTP `status_code` of 401 or 403 covers providers that do not.
    """
    if isinstance(exc, ModelAuthenticationError | ModelPermissionDeniedError):
        return True
    if isinstance(exc, TypeError):
        texts = [str(exc), str(exc.__cause__)]
        return any(marker in text for marker in _MISSING_KEY_MARKERS for text in texts)
    return _status_code(exc) in (401, 403)


def is_transient(exc: BaseException) -> bool:
    """Transport failure worth retrying: 429, 5xx (529 included), timeouts and connection errors. Never auth.

    The application never names a provider SDK. `langchain-anthropic` re-raises every SDK error as a langchain
    `ModelError` that says whether it is retryable (rate limit, overload and server errors, connection errors,
    timeouts); anything else counts if it is a builtin `TimeoutError` or `ConnectionError`, or carries an HTTP
    `status_code` of 429 or 500 and up, which covers other providers.
    """
    if is_auth_error(exc):
        return False
    if isinstance(exc, ModelError) and exc.is_retryable:
        return True
    if isinstance(exc, TimeoutError | ConnectionError):
        return True
    status = _status_code(exc)
    return status is not None and (status == 429 or status >= TRANSIENT_STATUS_FLOOR)


@dataclass
class ClassifierInput:
    """Everything one classification needs. `transcript_text` is the full text; the graph cuts it to `n_chars`.

    `existing_names` are the lower-cased names of every category, active or not; `reserved_names` is
    `db.models.RESERVED_NAMES`. `provider` and `model` identify the chat model for the classifier version.
    """

    transcript_text: str
    folder_hint: str | None
    categories: list[CategoryOption]
    existing_names: set[str]
    reserved_names: Collection[str]
    n_chars: int
    provider: str
    model: str
    prompt_template: str = field(default=PROMPT_TEMPLATE)


class State(TypedDict):
    inp: ClassifierInput
    keyed: list[tuple[str, CategoryOption]]
    snapshot: list[dict[str, Any]]
    fingerprint: str
    schema: type[Classification]
    messages: list[BaseMessage]
    input_sha256: str
    raw: BaseMessage | None
    parsed: BaseModel | None
    parsing_error: BaseException | None
    errors: list[ValidationIssue]
    validation_log: list[dict[str, Any]]
    repair_attempts: int
    input_tokens: int
    output_tokens: int
    result: ClassificationResult | None
    failure: InvalidOutput | None


def _initial_state(inp: ClassifierInput) -> State:
    return State(
        inp=inp,
        keyed=[],
        snapshot=[],
        fingerprint="",
        schema=Classification,
        messages=[],
        input_sha256="",
        raw=None,
        parsed=None,
        parsing_error=None,
        errors=[],
        validation_log=[],
        repair_attempts=0,
        input_tokens=0,
        output_tokens=0,
        result=None,
        failure=None,
    )


class Classifier:
    """A compiled classifier graph around one chat model. Reusable and safe to call from several threads: a run keeps
    all its state in the graph's own state, nothing on the instance changes.

    Build the chat model without client-side retries (`max_retries=0` for `ChatAnthropic`); the transport retries
    are the graph's `RetryPolicy`.
    """

    def __init__(
        self,
        chat_model: BaseChatModel,
        *,
        max_repairs: int,
        transport_retries: int,
        t_high: float,
        retry_initial_interval: float = 1.0,
        retry_jitter: bool = True,
    ) -> None:
        self._chat = chat_model
        self._max_repairs = max_repairs
        self._max_attempts = transport_retries + 1
        self._t_high = t_high
        retry = RetryPolicy(
            initial_interval=retry_initial_interval,
            backoff_factor=2.0,
            max_attempts=self._max_attempts,
            jitter=retry_jitter,
            retry_on=is_transient,
        )
        graph = StateGraph(State)
        graph.add_node("build_prompt", self._build_prompt)
        graph.add_node("classify", self._classify, retry_policy=retry)
        graph.add_node("validate", self._validate)
        graph.add_node("repair", self._repair)
        graph.add_node("finalize", self._finalize)
        graph.add_node("fail_invalid_output", self._fail_invalid_output)
        graph.add_edge(START, "build_prompt")
        graph.add_edge("build_prompt", "classify")
        graph.add_edge("classify", "validate")
        graph.add_conditional_edges("validate", self._route, ["finalize", "repair", "fail_invalid_output"])
        graph.add_edge("repair", "classify")
        graph.add_edge("finalize", END)
        graph.add_edge("fail_invalid_output", END)
        self._graph = graph.compile()
        self._recursion_limit = 3 * (max_repairs + 1) + 4

    def run(self, inp: ClassifierInput) -> ClassificationResult:
        """Classify one transcript.

        Raises `LlmAuthError` on the first rejected credential, `LlmUnavailable` when transport retries are used up
        and `InvalidOutput` (with the full validation log) when the output is still invalid after the last repair.
        The first two carry the tokens of the model calls that completed before they were raised. Any other provider
        error (a 400, say) propagates unchanged.
        """
        # "values" streams the whole state after every step, so when a later model call fails, the state that holds
        # the tokens of the calls that did complete is still at hand
        initial = _initial_state(inp)
        final: Any = initial
        try:
            for step in self._graph.stream(initial, {"recursion_limit": self._recursion_limit}, stream_mode="values"):
                final = step
        except Exception as exc:
            spent = {"input_tokens": final["input_tokens"], "output_tokens": final["output_tokens"]}
            if isinstance(exc, LlmAuthError):
                exc.input_tokens, exc.output_tokens = spent["input_tokens"], spent["output_tokens"]
                raise
            if is_transient(exc):
                status = _status_code(exc)
                detail = f"{type(exc).__name__}" + (f" (HTTP {status})" if status else "")
                message = f"LLM unavailable after {self._max_attempts} attempts: {detail}"
                raise LlmUnavailable(message, **spent) from exc
            raise
        if final["failure"] is not None:
            raise final["failure"]
        return cast(ClassificationResult, final["result"])

    # --- nodes -------------------------------------------------------------------------------------------------

    def _build_prompt(self, state: State) -> dict[str, Any]:
        inp = state["inp"]
        if not inp.categories:
            raise ValueError("the classifier needs at least one active category")
        # One canonical order, so one fingerprint always maps to one snapshot and one set of keys. The ids are
        # UUIDv7, so this is creation order.
        keyed = assign_keys(sorted(inp.categories, key=lambda category: str(category.id)))
        snapshot = category_snapshot(keyed)
        messages = render_messages(inp.prompt_template, inp.n_chars, snapshot, inp.folder_hint, inp.transcript_text)
        return {
            "keyed": keyed,
            "snapshot": snapshot,
            "fingerprint": fingerprint(
                inp.provider,
                inp.model,
                inp.prompt_template,
                inp.n_chars,
                SCHEMA_VERSION,
                [category for _, category in keyed],
            ),
            "schema": classification_model([key for key, _ in keyed]),
            "messages": messages,
            "input_sha256": input_sha256(messages),  # first-call messages only, before any repair turn
        }

    def _classify(self, state: State) -> dict[str, Any]:
        structured = self._chat.with_structured_output(state["schema"], method="json_schema", include_raw=True)
        try:
            output = cast(dict[str, Any], structured.invoke(state["messages"]))
        except Exception as exc:
            if is_auth_error(exc):
                raise LlmAuthError(f"LLM credentials missing or rejected ({type(exc).__name__})") from exc
            raise
        raw: BaseMessage = output["raw"]
        usage = (raw.usage_metadata if isinstance(raw, AIMessage) else None) or {}
        return {
            "raw": raw,
            "parsed": output.get("parsed"),
            "parsing_error": output.get("parsing_error"),
            "input_tokens": state["input_tokens"] + int(usage.get("input_tokens", 0)),
            "output_tokens": state["output_tokens"] + int(usage.get("output_tokens", 0)),
        }

    def _validate(self, state: State) -> dict[str, Any]:
        attempt = state["repair_attempts"]
        inp = state["inp"]
        with get_tracer(__name__).start_as_current_span("tagging.validate") as span:
            issues = validate(
                state["parsed"],
                state["parsing_error"],
                [key for key, _ in state["keyed"]],
                {name.lower() for name in inp.existing_names},
                inp.reserved_names,
            )
            span.set_attribute(ATTR_ATTEMPT, attempt)
            span.set_attribute(ATTR_VALID, not issues)
            if issues:
                span.set_attribute(ATTR_ERROR_CODE, sorted({issue.code for issue in issues}))
        log = state["validation_log"]
        if issues:
            log = [*log, {"attempt": attempt, "errors": [issue.to_dict() for issue in issues]}]
        return {"errors": issues, "validation_log": log}

    def _route(self, state: State) -> str:
        if not state["errors"]:
            return "finalize"
        return "repair" if state["repair_attempts"] < self._max_repairs else "fail_invalid_output"

    def _repair(self, state: State) -> dict[str, Any]:
        attempt = state["repair_attempts"] + 1
        issues = state["errors"]
        codes = sorted({issue.code for issue in issues})
        with get_tracer(__name__).start_as_current_span("tagging.repair") as span:
            span.set_attribute(ATTR_ATTEMPT, attempt)
            span.set_attribute(ATTR_ERROR_CODE, codes)
            for issue in issues:
                tagging_repairs.add(1, {"error_code": issue.code})
        logger.info(
            "classifier output invalid (%s); repair attempt %d of %d", ", ".join(codes), attempt, self._max_repairs
        )
        raw = cast(BaseMessage, state["raw"])
        messages = [*state["messages"], echo_message(raw), HumanMessage(content=repair_request(issues))]
        return {"messages": messages, "repair_attempts": attempt}

    def _finalize(self, state: State) -> dict[str, Any]:
        inp = state["inp"]
        answer = cast(BaseModel, state["parsed"]).model_dump()
        categories = dict(state["keyed"])
        best = answer["best_existing"]
        best_category = categories[best["key"]]
        confidence = float(best["confidence"])
        alternatives = [
            {
                "category_id": str(categories[alt["key"]].id),
                "category_version": categories[alt["key"]].version,
                "confidence": float(alt["confidence"]),
            }
            for alt in answer["alternatives"]
        ]
        proposal = answer["new_category"]
        proposed = (
            {
                field_name: str(proposal[field_name]).strip()
                for field_name in ("name", "kind", "description", "rationale")
            }
            if proposal is not None
            else None
        )
        if proposed is not None:
            bucket = Bucket.new
            if confidence >= self._t_high:
                # soft check: logged, not repaired. No category name or text in the log.
                logger.warning(
                    "new category proposed although best confidence %.2f >= %.2f; stored in bucket new",
                    confidence,
                    self._t_high,
                )
        else:
            bucket = Bucket.high if confidence >= self._t_high else Bucket.low
        result = ClassificationResult(
            best_category_id=best_category.id,
            best_category_version=best_category.version,
            confidence=confidence,
            alternatives=alternatives,
            proposed_category=proposed,
            rationale=str(answer["rationale"]).strip(),
            bucket=bucket.value,
            repair_attempts=state["repair_attempts"],
            validation_log=state["validation_log"],
            input_tokens=state["input_tokens"],
            output_tokens=state["output_tokens"],
            input_sha256=state["input_sha256"],
            provider=inp.provider,
            model=inp.model,
            schema_version=SCHEMA_VERSION,
            prompt_template=inp.prompt_template,
            n_chars=inp.n_chars,
            category_snapshot=state["snapshot"],
            fingerprint=state["fingerprint"],
        )
        return {"result": result}

    def _fail_invalid_output(self, state: State) -> dict[str, Any]:
        failure = InvalidOutput(
            state["validation_log"],
            repair_attempts=state["repair_attempts"],
            input_tokens=state["input_tokens"],
            output_tokens=state["output_tokens"],
            input_sha256=state["input_sha256"],
        )
        return {"failure": failure}


def build_classifier(
    chat_model: BaseChatModel,
    *,
    max_repairs: int,
    transport_retries: int,
    t_high: float,
    retry_initial_interval: float = 1.0,
    retry_jitter: bool = True,
) -> Classifier:
    """Compile the classifier graph once; the result is reusable. `chat_model` comes from
    `init_chat_model(settings.LLM_MODEL, model_provider=settings.LLM_PROVIDER, max_retries=0)`.

    `transport_retries` is `LLM_TRANSPORT_RETRIES` (retries after the first try, per model call), `max_repairs` is
    `TAG_MAX_REPAIRS` and `t_high` is `TAG_T_HIGH`. Backoff doubles from `retry_initial_interval` seconds, with up
    to one second of random jitter unless `retry_jitter` is off (tests).
    """
    return Classifier(
        chat_model,
        max_repairs=max_repairs,
        transport_retries=transport_retries,
        t_high=t_high,
        retry_initial_interval=retry_initial_interval,
        retry_jitter=retry_jitter,
    )
