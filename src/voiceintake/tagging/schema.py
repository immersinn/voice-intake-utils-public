# SPDX-License-Identifier: AGPL-3.0-or-later
"""Classifier output schema and result types (design D5).

The model answers with a `Classification`. Its category keys are per request (`C1`…`Cn`), so the class is built by
`classification_model(keys)`. Pydantic only checks the *shape* of the answer (types, required fields); the content rules
(known keys, confidence range, name rules, …) live in `validator.validate`, so that every rule fails with its own D18
error code instead of one generic parse error. The key and kind enums are in the JSON schema the model is constrained
by, but not enforced when parsing.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from pydantic import BaseModel, Field, create_model

from voiceintake.db.enums import CategoryKind

SCHEMA_VERSION = 1
CATEGORY_KINDS: tuple[str, ...] = tuple(kind.value for kind in CategoryKind)
NAME_MAX_CHARS = 60

_KEY_DESC = "Category key from the list in the system message, for example C1"
_BEST_DESC = "The most likely existing category, always present"
_ALTERNATIVES_DESC = "Other plausible existing categories, distinct from best_existing"


@dataclass(frozen=True)
class CategoryOption:
    """One active category as offered to the model: identity, current version and the text the prompt shows."""

    id: uuid.UUID
    version: int
    name: str
    kind: str
    description: str


class CategoryChoice(BaseModel):
    key: str = Field(description=_KEY_DESC)
    confidence: float = Field(description="Confidence from 0.0 to 1.0")


class NewCategory(BaseModel):
    name: str = Field(description=f"Specific category name of 1 to {NAME_MAX_CHARS} characters")
    kind: str = Field(description="Kind of the new category", json_schema_extra={"enum": list(CATEGORY_KINDS)})
    description: str = Field(description="One sentence saying what belongs in the new category")
    rationale: str = Field(description="Why none of the existing categories fits")


class Classification(BaseModel):
    """The structured answer. Use `classification_model` to get the per-request class the model is asked for."""

    best_existing: CategoryChoice = Field(description=_BEST_DESC)
    alternatives: list[CategoryChoice] = Field(default_factory=list, description=_ALTERNATIVES_DESC)
    new_category: NewCategory | None = Field(
        default=None, description="A proposed new category, only if none of the existing ones fits"
    )
    rationale: str = Field(description="One or two sentences on why best_existing fits")


@lru_cache(maxsize=32)
def _model_for(keys: tuple[str, ...]) -> type[Classification]:
    key_field = Field(description=_KEY_DESC, json_schema_extra={"enum": list(keys)})
    choice = create_model("CategoryChoice", __base__=CategoryChoice, key=(str, key_field))
    fields: dict[str, Any] = {  # built dynamically, so typed loosely
        "best_existing": (choice, Field(description=_BEST_DESC)),
        "alternatives": (list[choice], Field(default_factory=list, description=_ALTERNATIVES_DESC)),  # type: ignore[valid-type]
    }
    return create_model("Classification", __base__=Classification, **fields)


def classification_model(keys: Sequence[str]) -> type[Classification]:
    """The `Classification` class whose JSON schema limits every category `key` to exactly `keys`."""
    if not keys:
        raise ValueError("at least one category key is needed")
    return _model_for(tuple(keys))


@dataclass(frozen=True)
class ClassificationResult:
    """A valid classification, ready for the worker to store.

    `alternatives` and `category_snapshot` are JSON-serialisable (UUIDs as strings) so they go straight into JSONB
    columns. The last block is what `versioning.get_or_create_classifier_version` needs.
    """

    best_category_id: uuid.UUID
    best_category_version: int
    confidence: float
    alternatives: list[dict[str, Any]]  # [{"category_id": str, "category_version": int, "confidence": float}]
    proposed_category: dict[str, str] | None  # {"name", "kind", "description", "rationale"}
    rationale: str
    bucket: str  # "high" | "low" | "new"
    repair_attempts: int
    validation_log: list[dict[str, Any]]  # [{"attempt": int, "errors": [{"code", "message", "options"}]}]
    input_tokens: int
    output_tokens: int
    input_sha256: str
    # classifier version inputs
    provider: str
    model: str
    schema_version: int
    prompt_template: str
    n_chars: int
    category_snapshot: list[dict[str, Any]]
    fingerprint: str
