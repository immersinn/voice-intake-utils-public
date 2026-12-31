# SPDX-License-Identifier: AGPL-3.0-or-later
"""A scripted fake chat model for the classifier graph (shared by the tagging, worker, CLI and API tests).

    from tagging.fake_llm import ScriptedChatModel, Reply, classification, rate_limited

    llm = ScriptedChatModel([rate_limited(), classification("C1", 0.91)])
    classifier = build_classifier(llm, max_repairs=2, transport_retries=3, t_high=0.8, retry_initial_interval=0.001,
                                  retry_jitter=False)

Each entry of the script answers one call of `llm.with_structured_output(schema, method="json_schema",
include_raw=True).invoke(messages)`, in order:

- a `dict`: the model's JSON answer; use `classification(...)` to build a valid one;
- a `str`: raw text the model "said" (for example text that is not JSON);
- a `Reply(output, input_tokens=…, output_tokens=…)`: the same, with explicit `usage_metadata`;
- an exception instance: raised by the call. `rate_limited()`, `server_error()`, `timeout()`, `connection_error()` and
  `auth_rejected()` build what `ChatAnthropic` itself raises: the classes of `langchain_anthropic.chat_models`, which
  are subclasses of the Anthropic SDK's errors and of langchain's `ModelError` family (`ModelRateLimitError`,
  `ModelAPIError`, `ModelTimeoutError`, `ModelConnectionError`, `ModelAuthenticationError`,
  `ModelPermissionDeniedError`). The classifier reads only the langchain classification.

The answer is parsed with langchain's own `PydanticOutputParser` against the schema the graph asked for, exactly like
the real `with_structured_output(..., include_raw=True)` chain, so the result is `{"raw": AIMessage, "parsed": model
or None, "parsing_error": exception or None}`. After a run, `llm.calls` holds the messages of every call (failed
transport attempts included) and `llm.schemas` the schema of every call. An exhausted script fails the test.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx2
from langchain_anthropic.chat_models import (
    AnthropicAPIError,
    AnthropicAuthenticationError,
    AnthropicConnectionError,
    AnthropicOverloadedError,
    AnthropicPermissionDeniedError,
    AnthropicRateLimitError,
    AnthropicTimeoutError,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import BaseModel, PrivateAttr

from voiceintake.tagging.fake_llm import structured_result

DEFAULT_INPUT_TOKENS = 100
DEFAULT_OUTPUT_TOKENS = 20


@dataclass(frozen=True)
class Reply:
    """A scripted answer with explicit token usage; `output` is a dict (sent as JSON) or a raw string."""

    output: dict[str, Any] | str
    input_tokens: int = DEFAULT_INPUT_TOKENS
    output_tokens: int = DEFAULT_OUTPUT_TOKENS


Step = dict[str, Any] | str | Reply | BaseException


def classification(
    key: str = "C1",
    confidence: float = 0.9,
    *,
    alternatives: Sequence[tuple[str, float]] = (),
    new_category: dict[str, str] | None = None,
    rationale: str = "The note is about this topic.",
) -> dict[str, Any]:
    """A model answer in the `Classification` shape; `new_category` has name, kind, description and rationale."""
    return {
        "best_existing": {"key": key, "confidence": confidence},
        "alternatives": [{"key": k, "confidence": c} for k, c in alternatives],
        "new_category": new_category,
        "rationale": rationale,
    }


ANTHROPIC_MESSAGES_URL = "https://api.anthropic.com/v1/messages"
OVERLOADED_STATUS = 529


def _request() -> httpx2.Request:
    return httpx2.Request("POST", ANTHROPIC_MESSAGES_URL)


def _response(status: int, message: str) -> httpx2.Response:
    return httpx2.Response(status, request=_request(), json={"type": "error", "error": {"message": message}})


def rate_limited() -> AnthropicRateLimitError:
    """HTTP 429, as `ChatAnthropic` re-raises it (a `ModelRateLimitError`, retryable)."""
    return AnthropicRateLimitError(message="rate limited", response=_response(429, "rate limited"), body=None)


def server_error(status: int = 500) -> AnthropicAPIError | AnthropicOverloadedError:
    """HTTP 5xx; 529 is the Anthropic overload error. Both are a retryable `ModelAPIError`."""
    response = _response(status, "server error")
    if status == OVERLOADED_STATUS:
        return AnthropicOverloadedError(message="server error", response=response, body=None)
    return AnthropicAPIError(message="server error", response=response, body=None)


def auth_rejected(status: int = 401) -> AnthropicAuthenticationError | AnthropicPermissionDeniedError:
    """HTTP 401 (`ModelAuthenticationError`) or 403 (`ModelPermissionDeniedError`); neither is retryable."""
    response = _response(status, "invalid x-api-key")
    if status == 401:
        return AnthropicAuthenticationError(message="invalid x-api-key", response=response, body=None)
    return AnthropicPermissionDeniedError(message="invalid x-api-key", response=response, body=None)


def timeout() -> AnthropicTimeoutError:
    """A request timeout (`ModelTimeoutError`, retryable)."""
    return AnthropicTimeoutError(_request())


def connection_error() -> AnthropicConnectionError:
    """The connection failed (`ModelConnectionError`, retryable)."""
    return AnthropicConnectionError(message="Connection error.", request=_request())


class ScriptedChatModel(BaseChatModel):
    """Answers each structured-output call from a script and records what it was asked."""

    _script: list[Step] = PrivateAttr(default_factory=list)
    _calls: list[list[BaseMessage]] = PrivateAttr(default_factory=list)
    _schemas: list[type[BaseModel]] = PrivateAttr(default_factory=list)

    def __init__(self, script: Sequence[Step]) -> None:
        super().__init__()
        self._script = list(script)

    @property
    def calls(self) -> list[list[BaseMessage]]:
        """The messages of every call so far, in order (a copy of the list the graph sent)."""
        return self._calls

    @property
    def schemas(self) -> list[type[BaseModel]]:
        return self._schemas

    @property
    def _llm_type(self) -> str:
        return "scripted-fake"

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        raise NotImplementedError("ScriptedChatModel only answers with_structured_output calls")

    def with_structured_output(self, schema: Any, *, include_raw: bool = False, **kwargs: Any) -> Runnable[Any, Any]:
        assert include_raw, "the classifier graph always asks for include_raw=True"
        assert kwargs.get("method") == "json_schema"

        def answer(messages: list[BaseMessage]) -> dict[str, Any]:
            return self._answer(schema, messages)

        return RunnableLambda(answer)

    def _answer(self, schema: type[BaseModel], messages: list[BaseMessage]) -> dict[str, Any]:
        self._calls.append(list(messages))
        self._schemas.append(schema)
        if not self._script:
            raise AssertionError(f"scripted chat model has no answer left for call {len(self._calls)}")
        step = self._script.pop(0)
        if isinstance(step, BaseException):
            raise step
        reply = step if isinstance(step, Reply) else Reply(step)
        content = reply.output if isinstance(reply.output, str) else json.dumps(reply.output)
        return structured_result(schema, content, reply.input_tokens, reply.output_tokens)
