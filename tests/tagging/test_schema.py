# SPDX-License-Identifier: AGPL-3.0-or-later
import anthropic
import pytest
from pydantic import ValidationError

from tagging.fake_llm import classification
from voiceintake.tagging.schema import CATEGORY_KINDS, SCHEMA_VERSION, classification_model


def test_schema_version_and_kinds() -> None:
    assert SCHEMA_VERSION == 1
    assert CATEGORY_KINDS == ("journal", "article", "project")


def test_keys_are_an_enum_in_the_json_schema() -> None:
    schema = classification_model(["C1", "C2", "C3"]).model_json_schema()
    choice = schema["$defs"]["CategoryChoice"]
    assert choice["properties"]["key"]["enum"] == ["C1", "C2", "C3"]
    assert schema["properties"]["best_existing"] == {
        "$ref": "#/$defs/CategoryChoice",
        "description": schema["properties"]["best_existing"]["description"],
    }
    assert schema["properties"]["alternatives"]["items"] == {"$ref": "#/$defs/CategoryChoice"}
    assert schema["$defs"]["NewCategory"]["properties"]["kind"]["enum"] == list(CATEGORY_KINDS)
    assert schema["required"] == ["best_existing", "rationale"]


def test_enum_survives_the_anthropic_schema_transform() -> None:
    transformed = anthropic.transform_schema(classification_model(["C1", "C2"]))
    assert transformed["$defs"]["CategoryChoice"]["properties"]["key"]["enum"] == ["C1", "C2"]


def test_models_are_per_request_and_cached() -> None:
    assert classification_model(["C1", "C2"]) is classification_model(("C1", "C2"))
    other = classification_model(["C1", "C2", "C3"])
    assert other is not classification_model(["C1", "C2"])
    assert other.model_json_schema()["$defs"]["CategoryChoice"]["properties"]["key"]["enum"] == ["C1", "C2", "C3"]


def test_no_keys_is_an_error() -> None:
    with pytest.raises(ValueError, match="at least one"):
        classification_model([])


def test_parsing_checks_shape_only() -> None:
    model = classification_model(["C1"])
    # content rules belong to the validator: an unknown key, a wild confidence and a bad kind still parse
    parsed = model.model_validate(
        classification("C9", 7.0, new_category={"name": "x", "kind": "poem", "description": "", "rationale": ""})
    )
    assert parsed.best_existing.key == "C9"
    assert parsed.best_existing.confidence == 7.0
    # shape errors do not
    with pytest.raises(ValidationError):
        model.model_validate({"best_existing": {"key": "C1"}, "rationale": "r"})
    with pytest.raises(ValidationError):
        model.model_validate({"rationale": "r"})


def test_optional_parts_default() -> None:
    parsed = classification_model(["C1"]).model_validate(
        {"best_existing": {"key": "C1", "confidence": 0.5}, "rationale": "r"}
    )
    assert parsed.alternatives == []
    assert parsed.new_category is None
