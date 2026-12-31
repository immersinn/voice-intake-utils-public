# SPDX-License-Identifier: AGPL-3.0-or-later
"""A canned chat model for `LLM_PROVIDER=fake` (throwaway stacks only; see `voiceintake.stt.fake` for the fixtures).

`FixtureChatModel` answers the classifier graph's `with_structured_output(schema, method="json_schema",
include_raw=True)` call without a network. It reads the transcript and the category list out of the prompt the graph
rendered, finds the fixture whose transcript the prompt shows, and answers with that fixture's classification, mapping
category names to the per-request keys (`C1`…). With no match it answers with the first category at confidence 0.5.
"""

import json
import re
from typing import Any

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import BaseModel

from voiceintake.stt.fake import FakeFixtures, FixtureClassification, FixtureRecording
from voiceintake.tagging.schema import CATEGORY_KINDS

FAKE_INPUT_TOKENS = 100
FAKE_OUTPUT_TOKENS = 20
MISS_CONFIDENCE = 0.5  # below the default TAG_T_HIGH: lands in the low bucket
MISS_RATIONALE = "Fake answer: the transcript matches no fixture, so the first category is offered."
_TRANSCRIPT_MARKER = "Transcript:\n"
_SHOWN_LIMIT = re.compile(r"first (\d+) characters")  # the system prompt states the excerpt limit (n_chars)
_CATEGORY_LINE = re.compile(rf"^(C\d+): (.+?) \(({'|'.join(re.escape(k) for k in CATEGORY_KINDS)})\) — ", re.MULTILINE)


def structured_result(schema: type[BaseModel], content: str, input_tokens: int, output_tokens: int) -> dict[str, Any]:
    """What `with_structured_output(schema, include_raw=True)` returns for a model that said `content`."""
    raw = AIMessage(
        content=content,
        usage_metadata={
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
    )
    parsed: BaseModel | None = None
    parsing_error: Exception | None = None
    try:
        parsed = PydanticOutputParser(pydantic_object=schema).parse_result([ChatGeneration(message=raw)])
    except OutputParserException as exc:
        parsing_error = exc
    return {"raw": raw, "parsed": parsed, "parsing_error": parsing_error}


def _first_text(messages: list[BaseMessage], kind: type[BaseMessage]) -> str:
    return next((m.text for m in messages if isinstance(m, kind)), "")


def _answer_for(recording: FixtureRecording | None, keys: dict[str, str]) -> dict[str, Any]:
    """The model's JSON answer; `keys` maps lower-cased category names to keys, in prompt order."""
    first = next(iter(keys.values()))
    classification = recording.classification if recording else None
    if classification is None:
        return _classification(first, MISS_CONFIDENCE, [], None, MISS_RATIONALE)
    return _from_fixture(classification, keys, first)


def _from_fixture(fx: FixtureClassification, keys: dict[str, str], first: str) -> dict[str, Any]:
    best = keys.get(fx.best.strip().lower(), first)
    seen = {best}
    alternatives: list[tuple[str, float]] = []
    for alt in fx.alternatives:
        key = keys.get(alt.category.strip().lower())
        if key is not None and key not in seen:
            seen.add(key)
            alternatives.append((key, min(alt.confidence, fx.confidence)))
    proposal = None
    if fx.proposal is not None:
        proposal = {**fx.proposal.model_dump(), "rationale": fx.rationale}
    return _classification(best, fx.confidence, alternatives, proposal, fx.rationale)


def _classification(
    key: str, confidence: float, alternatives: list[tuple[str, float]], new: dict[str, str] | None, rationale: str
) -> dict[str, Any]:
    return {
        "best_existing": {"key": key, "confidence": confidence},
        "alternatives": [{"key": k, "confidence": c} for k, c in alternatives],
        "new_category": new,
        "rationale": rationale,
    }


class FixtureChatModel(BaseChatModel):
    """Answers every structured-output call from the fixtures, or with the default answer when none matches."""

    fixtures: FakeFixtures

    @property
    def _llm_type(self) -> str:
        return "fixture-fake"

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        raise NotImplementedError("FixtureChatModel only answers with_structured_output calls")

    def with_structured_output(self, schema: Any, *, include_raw: bool = False, **kwargs: Any) -> Runnable[Any, Any]:
        if not include_raw or kwargs.get("method") != "json_schema":
            raise ValueError(
                "the fake model supports only with_structured_output(method='json_schema', include_raw=True)"
            )

        def answer(messages: list[BaseMessage]) -> dict[str, Any]:
            content = json.dumps(self._answer(messages))
            return structured_result(schema, content, FAKE_INPUT_TOKENS, FAKE_OUTPUT_TOKENS)

        return RunnableLambda(answer)

    def _answer(self, messages: list[BaseMessage]) -> dict[str, Any]:
        keys = {
            m.group(2).strip().lower(): m.group(1)
            for m in _CATEGORY_LINE.finditer(_first_text(messages, SystemMessage))
        }
        if not keys:
            raise ValueError("the prompt lists no categories")
        limit = _SHOWN_LIMIT.search(_first_text(messages, SystemMessage))
        return _answer_for(
            self._find(_first_text(messages, HumanMessage), int(limit.group(1)) if limit else None), keys
        )

    def _find(self, user_message: str, limit: int | None = None) -> FixtureRecording | None:
        """The fixture whose text is what the prompt shows; failing that, when the shown text was cut at `limit`
        characters (or the limit is unknown), the first fixture that starts with it."""
        _, marker, shown = user_message.partition(_TRANSCRIPT_MARKER)
        shown = " ".join(shown.split())
        if not marker or not shown:
            return None
        recordings = list(self.fixtures.recordings.values())
        exact = next((r for r in recordings if r.text == shown), None)
        if exact is not None or (limit is not None and len(shown) < limit):
            return exact
        # the prompt shows only the first n_chars characters, so a longer fixture text matches by its prefix
        return next((r for r in recordings if r.text.startswith(shown)), None)
