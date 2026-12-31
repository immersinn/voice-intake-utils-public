# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic output validator (design D5, D18). Pure: no model, database or file access.

Every rule has its own D18 error code. Each issue carries a one-line message and the valid options, which the repair
request shows to the model. Messages never quote the transcript.
"""

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from voiceintake.db.enums import ErrorCode
from voiceintake.tagging.schema import CATEGORY_KINDS, NAME_MAX_CHARS

MAX_ECHO_CHARS = 80  # model-supplied text echoed into a message is cut to this


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    options: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {"code": self.code, "message": self.message, "options": list(self.options)}


def _clip(text: str) -> str:
    return text if len(text) <= MAX_ECHO_CHARS else text[:MAX_ECHO_CHARS] + "…"


def _num(value: float) -> str:
    return f"{value:g}"


def describe_parsing_error(error: BaseException) -> str:
    """One line on why parsing failed, without the model output (the parser's own message quotes it)."""
    cause = error.__cause__ or error
    if isinstance(cause, ValidationError):
        parts = [f"{'.'.join(str(p) for p in e['loc']) or 'output'}: {e['msg']}" for e in cause.errors()]
        return _clip("; ".join(parts)) if parts else "output does not match the schema"
    if isinstance(cause, json.JSONDecodeError):
        return f"output is not valid JSON (line {cause.lineno}, column {cause.colno})"
    return f"output could not be parsed ({type(error).__name__})"


def _unique(issues: list[ValidationIssue]) -> list[ValidationIssue]:
    seen: set[tuple[str, str]] = set()
    unique: list[ValidationIssue] = []
    for issue in issues:
        if (issue.code, issue.message) not in seen:
            seen.add((issue.code, issue.message))
            unique.append(issue)
    return unique


def validate(
    parsed: BaseModel | None,
    parsing_error: BaseException | None,
    request_keys: Sequence[str],
    existing_names_lower: Collection[str],
    reserved_names: Collection[str],
) -> list[ValidationIssue]:
    """Check one model answer; an empty list means it is valid.

    `parsed` and `parsing_error` are the `parsed` and `parsing_error` entries of the structured-output result.
    `request_keys` are the keys sent in the prompt (in prompt order), `existing_names_lower` every category name,
    active or not, and `reserved_names` the catch-all names (`db.models.RESERVED_NAMES`). Names are compared stripped
    and lower-cased.
    """
    if parsed is None or parsing_error is not None:
        reason = describe_parsing_error(parsing_error) if parsing_error is not None else "no output was parsed"
        return [ValidationIssue(ErrorCode.schema_error.value, f"output does not match the schema: {reason}")]

    data = parsed.model_dump()
    keys = list(request_keys)
    issues: list[ValidationIssue] = []

    best = data["best_existing"]
    alternatives: list[dict[str, Any]] = data["alternatives"]
    best_key: str = best["key"]
    best_confidence: float = best["confidence"]

    # keys sent in the request
    for key in [best_key, *(str(alt["key"]) for alt in alternatives)]:
        if key not in keys:
            issues.append(
                ValidationIssue(
                    ErrorCode.unknown_key.value,
                    f"unknown category key {_clip(key)}; valid keys are {', '.join(keys)}",
                    tuple(keys),
                )
            )

    # alternatives are distinct and do not repeat the best key
    other_keys = tuple(key for key in keys if key != best_key)
    seen: set[str] = set()
    for alt in alternatives:
        key = str(alt["key"])
        if key == best_key:
            message = f"alternative {_clip(key)} repeats best_existing; alternatives must differ from it"
        elif key in seen:
            message = f"alternative {_clip(key)} is listed more than once"
        else:
            seen.add(key)
            continue
        issues.append(ValidationIssue(ErrorCode.duplicate_alternative.value, message, other_keys))

    # confidences in [0, 1] (written so that NaN fails), alternatives not above the best
    scored = [(best_key, best_confidence), *((str(alt["key"]), float(alt["confidence"])) for alt in alternatives)]
    for key, confidence in scored:
        if not 0.0 <= confidence <= 1.0:
            issues.append(
                ValidationIssue(
                    ErrorCode.confidence_range.value,
                    f"confidence {_num(confidence)} for {_clip(key)} is outside 0 to 1",
                    ("a number from 0 to 1",),
                )
            )
    for key, confidence in scored[1:]:
        if confidence > best_confidence:
            issues.append(
                ValidationIssue(
                    ErrorCode.confidence_order.value,
                    f"alternative {_clip(key)} has confidence {_num(confidence)}, above best_existing's "
                    f"{_num(best_confidence)}; alternatives must not exceed it",
                    (f"at most {_num(best_confidence)}",),
                )
            )

    if not str(data["rationale"]).strip():
        issues.append(
            ValidationIssue(
                ErrorCode.empty_rationale.value, "rationale is empty; give a short reason", ("non-empty text",)
            )
        )

    if data["new_category"] is not None:
        issues.extend(_validate_new_category(data["new_category"], existing_names_lower, reserved_names))

    return _unique(issues)


def _validate_new_category(
    proposal: dict[str, str], existing_names_lower: Collection[str], reserved_names: Collection[str]
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    name = proposal["name"].strip()
    folded = name.lower()

    if not name:
        # D18 has no empty-name code: an empty name breaks the schema's "1 to 60 characters"
        issues.append(
            ValidationIssue(
                ErrorCode.schema_error.value,
                f"new category name is empty; give 1 to {NAME_MAX_CHARS} characters or no new category",
                (f"1 to {NAME_MAX_CHARS} characters", "no new category"),
            )
        )
    elif len(name) > NAME_MAX_CHARS:
        issues.append(
            ValidationIssue(
                ErrorCode.name_too_long.value,
                f"new category name is {len(name)} characters; the limit is {NAME_MAX_CHARS}",
                (f"at most {NAME_MAX_CHARS} characters",),
            )
        )
    if folded in {n.strip().lower() for n in reserved_names}:
        issues.append(
            ValidationIssue(
                ErrorCode.reserved_name.value,
                f"new category name '{_clip(name)}' is a reserved catch-all name; "
                "propose a specific category name or no new category",
                ("a specific category name", "no new category"),
            )
        )
    if folded in {n.strip().lower() for n in existing_names_lower}:
        issues.append(
            ValidationIssue(
                ErrorCode.duplicate_name.value,
                f"new category name '{_clip(name)}' matches an existing category; "
                "propose a different name or no new category",
                ("a name no category uses", "no new category"),
            )
        )
    if proposal["kind"] not in CATEGORY_KINDS:
        issues.append(
            ValidationIssue(
                ErrorCode.invalid_kind.value,
                f"new category kind '{_clip(proposal['kind'])}' is not valid; "
                f"valid kinds are {', '.join(CATEGORY_KINDS)}",
                CATEGORY_KINDS,
            )
        )
    if not proposal["description"].strip():
        issues.append(
            ValidationIssue(
                ErrorCode.empty_description.value,
                "new category description is empty; say what belongs in it",
                ("non-empty text",),
            )
        )
    return issues
