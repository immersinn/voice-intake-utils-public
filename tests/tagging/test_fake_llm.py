# SPDX-License-Identifier: AGPL-3.0-or-later
import uuid
from typing import Any

import pytest

from voiceintake.config import Settings
from voiceintake.stt.fake import FakeFixtures
from voiceintake.tagging.fake_llm import MISS_CONFIDENCE, FixtureChatModel
from voiceintake.tagging.graph import ClassifierInput, build_classifier
from voiceintake.tagging.schema import CategoryOption
from voiceintake.worker.tag import create_chat_model

JOURNAL = CategoryOption(uuid.UUID(int=1), 1, "Journal", "journal", "Daily notes (private).")
ARTICLE = CategoryOption(uuid.UUID(int=2), 1, "Article (drafts)", "article", "Ideas — for articles.")
PROJECT = CategoryOption(uuid.UUID(int=3), 3, "VoiceIntake", "project", "This project.")

LONG_TEXT = "alpha " * 10
FIXTURES = FakeFixtures.model_validate(
    {
        "recordings": {
            "a": {
                "duration_s": 5,
                "segments": [{"start": 0, "end": 5, "text": "I wrote about my day"}],
                "classification": {
                    "best": "article (DRAFTS)",
                    "confidence": 0.93,
                    "alternatives": [
                        {"category": "Journal", "confidence": 0.99},
                        {"category": "Article (drafts)", "confidence": 0.5},
                        {"category": "No such", "confidence": 0.2},
                    ],
                    "rationale": "Because.",
                },
            },
            "b": {
                "duration_s": 5,
                "segments": [{"start": 0, "end": 5, "text": "Let us fix  the roof"}],
                "classification": {
                    "best": "Unknown name",
                    "confidence": 0.6,
                    "proposal": {"name": "Home Renovation", "kind": "project", "description": "Work on the house."},
                    "rationale": "No fit.",
                },
            },
            "c": {"duration_s": 5, "segments": [{"start": 0, "end": 5, "text": LONG_TEXT}]},
        }
    }
)


def run(text: str, n_chars: int = 2000, categories: list[CategoryOption] | None = None) -> Any:
    classifier = build_classifier(FixtureChatModel(fixtures=FIXTURES), max_repairs=0, transport_retries=0, t_high=0.8)
    return classifier.run(
        ClassifierInput(
            transcript_text=text,
            folder_hint=None,
            categories=categories or [JOURNAL, ARTICLE, PROJECT],
            existing_names={"journal", "article (drafts)", "voiceintake"},
            reserved_names=["other"],
            n_chars=n_chars,
            provider="fake",
            model="fake",
        )
    )


def test_match_maps_names_to_keys() -> None:
    result = run("I wrote about my day")
    assert result.best_category_id == ARTICLE.id
    assert result.confidence == 0.93
    assert result.bucket == "high"
    # capped at the best confidence; repeated and unknown names dropped
    assert result.alternatives == [{"category_id": str(JOURNAL.id), "category_version": 1, "confidence": 0.93}]
    assert result.rationale == "Because."
    assert (result.input_tokens, result.output_tokens) == (100, 20)


def test_miss_answers_with_the_first_category() -> None:
    result = run("something nobody scripted")
    assert result.best_category_id == JOURNAL.id
    assert result.confidence == MISS_CONFIDENCE
    assert result.bucket == "low"
    assert "Fake answer" in result.rationale


def test_proposal_and_unknown_best_name() -> None:
    result = run("Let us fix the roof")
    assert result.bucket == "new"
    assert result.best_category_id == JOURNAL.id
    assert result.proposed_category == {
        "name": "Home Renovation",
        "kind": "project",
        "description": "Work on the house.",
        "rationale": "No fit.",
    }


def test_a_fixture_without_classification_gets_the_default_answer() -> None:
    assert run(LONG_TEXT.strip()).confidence == MISS_CONFIDENCE


def test_a_longer_fixture_matches_by_the_excerpt_the_prompt_shows() -> None:
    assert run("I wrote about my day", n_chars=10).confidence == 0.93  # "I wrote abo" is a prefix of the fixture text
    assert run("I wrote about my day and then some").confidence == MISS_CONFIDENCE  # the text is longer: a miss


@pytest.mark.parametrize("reverse", [False, True])
def test_a_short_note_gets_its_own_fixture_not_a_longer_one_it_prefixes(reverse: bool) -> None:
    entries = [
        (
            "short",
            {
                "duration_s": 1,
                "segments": [{"start": 0, "end": 1, "text": "buy milk"}],
                "classification": {"best": "Journal", "confidence": 0.71},
            },
        ),
        (
            "long",
            {
                "duration_s": 1,
                "segments": [{"start": 0, "end": 1, "text": "buy milk and eggs"}],
                "classification": {"best": "Journal", "confidence": 0.82},
            },
        ),
    ]
    fixtures = FakeFixtures.model_validate({"recordings": dict(entries[::-1] if reverse else entries)})
    classifier = build_classifier(FixtureChatModel(fixtures=fixtures), max_repairs=0, transport_retries=0, t_high=0.8)

    def confidence(text: str, n_chars: int = 2000) -> float:
        return classifier.run(
            ClassifierInput(
                transcript_text=text,
                folder_hint=None,
                categories=[JOURNAL],
                existing_names={"journal"},
                reserved_names=["other"],
                n_chars=n_chars,
                provider="fake",
                model="fake",
            )
        ).confidence

    assert confidence("buy milk") == 0.71
    assert confidence("buy milk and eggs") == 0.82
    assert confidence("buy milk and eggs and more", n_chars=17) == 0.82  # cut at the limit: prefix match
    assert confidence("buy milk and bread") == MISS_CONFIDENCE


def test_empty_transcript_misses() -> None:
    assert run("").confidence == MISS_CONFIDENCE


def test_unsupported_calls_and_missing_categories_are_errors() -> None:
    model = FixtureChatModel(fixtures=FakeFixtures())
    with pytest.raises(ValueError, match="supports only"):
        model.with_structured_output(dict)
    with pytest.raises(NotImplementedError):
        model.invoke("hi")
    with pytest.raises(ValueError, match="lists no categories"):
        model._answer([])  # pyright: ignore[reportPrivateUsage]


def test_create_chat_model_returns_the_fake(tmp_path: Any) -> None:
    fixtures = tmp_path / "f.json"
    fixtures.write_text('{"recordings": {}}')
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        LLM_PROVIDER="fake",
        VI_ALLOW_FAKES=True,
        FAKE_FIXTURES=str(fixtures),
    )
    assert isinstance(create_chat_model(settings), FixtureChatModel)
