# SPDX-License-Identifier: AGPL-3.0-or-later
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from typing import Any

import pytest
from db_helpers import (
    assign,
    make_pending_suggestion,
    make_recording,
    make_review,
    make_suggestion,
    make_transcript,
    seed_category,
    wait_for_lock_wait,
)
from pytest import ExceptionInfo
from sqlalchemy import Engine, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from voiceintake.config import Settings, get_settings
from voiceintake.db.enums import (
    Bucket,
    CategoryKind,
    CategoryOrigin,
    ErrorCode,
    SuggestionStatus,
    TranscriptStatus,
)
from voiceintake.db.models import RESERVED_NAMES, Category, CategoryVersion, TagSuggestion
from voiceintake.tagging.categories import (
    NAME_MAX_LENGTH,
    CategoryEdit,
    CategoryError,
    active_categories,
    category_names,
    count_flagged,
    create_category,
    edit_category,
    flagged_condition,
    get_category,
    get_versions,
    usage_count,
    usage_counts,
    validate_description,
    validate_kind,
    validate_name,
)

EDITOR = "tester"


@pytest.fixture(autouse=True)
def _settings(settings: Settings) -> Settings:
    """Isolate from `.env`: `get_settings()` is cleared after each test."""
    return settings


def _create(session: Session, name: str = "Ideas", **kw: Any) -> Category:
    values: dict[str, Any] = {
        "name": name,
        "kind": CategoryKind.project.value,
        "description": "Loose ideas.",
        "origin": CategoryOrigin.human,
        "edited_by": EDITOR,
    }
    values.update(kw)
    return create_category(session, **values)


def _edit(session: Session, category: Category, **kw: Any) -> CategoryEdit:
    return edit_category(session, category.id, expected_version=category.version, edited_by=EDITOR, **kw)


def _history(session: Session, category: Category) -> list[CategoryVersion]:
    return get_versions(session, category.id)


def _error(code: ErrorCode, field: str | None = None) -> AbstractContextManager[ExceptionInfo[CategoryError]]:
    """`pytest.raises` for a `CategoryError` with this code and field."""
    return pytest.raises(CategoryError, check=lambda e: (e.code, e.field) == (code.value, field))


# --- seed state --------------------------------------------------------------------------------------------------


def test_seed_state(session: Session) -> None:
    categories = active_categories(session)
    assert [(c.name, c.kind, c.origin, c.version, c.active) for c in categories] == [
        ("Article", "article", "seed", 1, True),
        ("Journal", "journal", "seed", 1, True),
        ("VoiceIntake", "project", "seed", 1, True),
    ]
    for category in categories:
        (row,) = _history(session, category)
        assert (row.version, row.name, row.kind, row.description, row.active, row.edited_by) == (
            1,
            category.name,
            category.kind,
            category.description,
            True,
            "seed",
        )


# --- create ------------------------------------------------------------------------------------------------------


def test_create_human_category_is_version_one_with_history(session: Session) -> None:
    category = _create(session, "  Home Renovation  ", description="  Rooms and builders.  ", change_note=" first ")
    assert (category.name, category.description, category.origin) == ("Home Renovation", "Rooms and builders.", "human")
    assert (category.version, category.active, category.kind) == (1, True, "project")
    assert category.id.version == 7
    assert category.created_at == category.updated_at
    (row,) = _history(session, category)
    assert (row.version, row.name, row.kind, row.description, row.active) == (
        1,
        "Home Renovation",
        "project",
        "Rooms and builders.",
        True,
    )
    assert (row.edited_by, row.change_note, row.edited_at) == (EDITOR, "first", category.created_at)


def test_create_suggested_origin_and_blank_note(session: Session) -> None:
    category = _create(session, origin=CategoryOrigin.suggested, change_note="   ")
    assert category.origin == "suggested"
    assert _history(session, category)[0].change_note is None


def test_create_does_not_commit(session: Session) -> None:
    category_id = _create(session).id
    session.rollback()
    assert session.get(Category, category_id) is None
    assert session.scalars(select(CategoryVersion).where(CategoryVersion.category_id == category_id)).all() == []


def test_name_of_exactly_the_maximum_length_is_accepted(session: Session) -> None:
    assert len(_create(session, "x" * NAME_MAX_LENGTH).name) == NAME_MAX_LENGTH


@pytest.mark.parametrize("name", ["", "   ", "x" * (NAME_MAX_LENGTH + 1)])
def test_create_rejects_empty_or_long_name(session: Session, name: str) -> None:
    with _error(ErrorCode.validation_error, "name"):
        _create(session, name)


@pytest.mark.parametrize("kind", ["", "Journal", "other", "PROJECT"])
def test_create_rejects_unknown_kind(session: Session, kind: str) -> None:
    with _error(ErrorCode.validation_error, "kind"):
        _create(session, kind=kind)


@pytest.mark.parametrize("description", ["", "  \n "])
def test_create_rejects_blank_description(session: Session, description: str) -> None:
    with _error(ErrorCode.validation_error, "description"):
        _create(session, description=description)


def test_rejected_create_writes_nothing(session: Session) -> None:
    with _error(ErrorCode.reserved_name, "name"):
        _create(session, "Other")
    assert len(session.scalars(select(Category)).all()) == 3


def test_validators_return_normalised_values(session: Session) -> None:
    assert validate_name(session, "  Fresh name ") == "Fresh name"
    assert validate_kind("article") == "article"
    assert validate_kind(CategoryKind.journal) == "journal"
    assert validate_description("  text ") == "text"


def test_category_error_carries_code_message_and_field() -> None:
    err = CategoryError(ErrorCode.stale_version, "moved on", "expected_version")
    assert (err.code, err.message, err.field, str(err)) == ("stale_version", "moved on", "expected_version", "moved on")
    assert CategoryError(ErrorCode.not_found, "gone").field is None


# --- reserved and duplicate names -------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["other", "Other", "MISC", "Miscellaneous", "uncategorized", "Uncategorised", "None"])
def test_reserved_names_rejected_in_any_case(session: Session, name: str) -> None:
    with _error(ErrorCode.reserved_name, "name"):
        validate_name(session, name)
    with _error(ErrorCode.reserved_name, "name"):
        _create(session, f"  {name}  ")


def test_reserved_names_are_fixed_in_code(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """The list is `db.models.RESERVED_NAMES`, the one the CHECK constraint uses; the environment cannot change it."""
    monkeypatch.setenv("CATEGORY_RESERVED_NAMES", "Stuff, things")  # the retired setting is ignored
    get_settings.cache_clear()
    for name in RESERVED_NAMES:
        with _error(ErrorCode.reserved_name, "name"):
            validate_name(session, name.upper())
    assert validate_name(session, "things") == "things"


def test_rename_to_reserved_name_rejected(session: Session) -> None:
    with _error(ErrorCode.reserved_name, "name"):
        _edit(session, seed_category(session), name="General")


@pytest.mark.parametrize("name", ["journal", "JOURNAL", " Journal "])
def test_duplicate_name_rejected_in_any_case(session: Session, name: str) -> None:
    with _error(ErrorCode.duplicate_name, "name"):
        _create(session, name)


def test_inactive_category_still_blocks_its_name(session: Session) -> None:
    ideas = _create(session, "Ideas")
    _edit(session, ideas, active=False)
    with _error(ErrorCode.duplicate_name, "name"):
        _create(session, "IDEAS")


def test_rename_to_another_categorys_name_rejected(session: Session) -> None:
    with _error(ErrorCode.duplicate_name, "name"):
        _edit(session, seed_category(session, "Article"), name="journal")


def test_rename_to_other_case_of_own_name_allowed(session: Session) -> None:
    journal = seed_category(session)
    result = _edit(session, journal, name="JOURNAL")
    assert (result.changed, result.category.name, result.category.version) == (True, "JOURNAL", 2)
    assert validate_name(session, "journal", exclude_id=journal.id) == "journal"


def _lose_the_name_race(engine: Engine, loser: Any) -> tuple[Any, int]:
    """Run `loser(session)` in a thread while another session holds an uncommitted create of "Racing Name".

    The loser's duplicate check runs before the other session commits, so it passes and its write queues behind the
    other transaction's unique index entry; only then does the winner commit. Returns what `loser` returned and the
    number of categories it sees afterwards on the same (still usable) session.
    """
    with Session(engine) as winner, ThreadPoolExecutor(max_workers=1) as pool:
        _create(winner, "Racing Name")  # flushed, not committed

        def run() -> tuple[Any, int]:
            with Session(engine) as other:
                try:
                    outcome: Any = loser(other)
                except CategoryError as exc:
                    outcome = exc
                return outcome, len(active_categories(other))

        pending = pool.submit(run)
        wait_for_lock_wait(engine)
        winner.commit()
        return pending.result(timeout=10)


def test_create_losing_the_name_race_is_a_duplicate_name(session: Session, migrated_engine: Engine) -> None:
    outcome, visible = _lose_the_name_race(migrated_engine, lambda other: _create(other, "racing name"))
    assert isinstance(outcome, CategoryError)
    assert (outcome.code, outcome.field) == (ErrorCode.duplicate_name.value, "name")
    assert "racing name" in outcome.message
    assert visible == 4  # the seeds and the winner's category; the loser's savepoint left its session usable
    session.rollback()
    assert [c.name for c in active_categories(session) if c.name.lower() == "racing name"] == ["Racing Name"]


def test_rename_losing_the_name_race_is_a_duplicate_name_and_changes_nothing(
    session: Session, migrated_engine: Engine
) -> None:
    journal = seed_category(session)
    outcome, _ = _lose_the_name_race(migrated_engine, lambda other: _edit(other, journal, name="RACING NAME"))
    assert isinstance(outcome, CategoryError)
    assert (outcome.code, outcome.field) == (ErrorCode.duplicate_name.value, "name")
    session.rollback()
    session.refresh(journal)
    assert (journal.name, journal.version) == ("Journal", 1)
    assert len(_history(session, journal)) == 1


def test_an_integrity_error_that_is_not_the_name_index_is_not_swallowed(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the unique name index is a `duplicate_name`; any other database refusal still surfaces as it is."""
    monkeypatch.setattr("voiceintake.tagging.categories.validate_name", lambda _session, name, **_kw: name)
    with pytest.raises(IntegrityError, match="ck_categories_reserved_name"):
        _create(session, "Other")  # a reserved name the database refuses, past the service's own check
    session.rollback()
    with pytest.raises(IntegrityError, match="ck_categories_reserved_name"):
        _edit(session, seed_category(session), name="Other")
    session.rollback()


# --- edits and versioning ---------------------------------------------------------------------------------------


def test_edit_bumps_version_once_and_appends_history(session: Session) -> None:
    article = seed_category(session, "Article")
    before = {"name": article.name, "kind": article.kind, "description": article.description}
    updated_before = article.updated_at

    result = _edit(session, article, description="  A new description.  ", change_note="reworded")

    assert (result.changed, result.category is article) == (True, True)
    assert (article.version, article.description) == (2, "A new description.")
    assert article.updated_at > updated_before
    first, second = _history(session, article)
    assert (first.version, first.name, first.kind, first.description) == (1, *before.values())
    assert first.edited_by == "seed" and first.change_note is None
    assert (second.version, second.name, second.kind, second.description, second.active) == (
        2,
        "Article",
        "article",
        "A new description.",
        True,
    )
    assert (second.edited_by, second.change_note, second.edited_at) == (EDITOR, "reworded", article.updated_at)


def test_earlier_versions_stay_unchanged_across_edits(session: Session) -> None:
    category = _create(session, "Ideas", description="v1 text")
    _edit(session, category, description="v2 text")
    _edit(session, category, name="Ideas box", kind="journal")
    _edit(session, category, active=False)

    history = _history(session, category)
    assert [(v.version, v.name, v.kind, v.description, v.active) for v in history] == [
        (1, "Ideas", "project", "v1 text", True),
        (2, "Ideas", "project", "v2 text", True),
        (3, "Ideas box", "journal", "v2 text", True),
        (4, "Ideas box", "journal", "v2 text", False),
    ]
    assert category.version == 4


def test_several_fields_in_one_edit_are_one_version(session: Session) -> None:
    category = _create(session)
    result = _edit(session, category, name="Notions", kind="article", description="New", active=False)
    assert result.category.version == 2
    (_, second) = _history(session, category)
    assert (second.name, second.kind, second.description, second.active) == ("Notions", "article", "New", False)


def test_rename_keeps_uuid_and_references(session: Session) -> None:
    voice = seed_category(session, "VoiceIntake")
    suggestion = make_pending_suggestion(session, voice)
    rec = make_recording(session)
    review = assign(session, rec, suggestion, voice)
    uuid_before = voice.id

    result = _edit(session, voice, name="Voice Intake")

    assert (result.category.id, result.category.name, result.category.version) == (uuid_before, "Voice Intake", 2)
    session.refresh(suggestion)
    session.refresh(review)
    session.refresh(rec)
    assert (suggestion.best_category_id, review.final_category_id, rec.category_id) == (uuid_before,) * 3
    assert usage_counts(session) == {uuid_before: 1}


def test_activate_and_deactivate_are_versioned(session: Session) -> None:
    article = seed_category(session, "Article")
    assert _edit(session, article, active=False).category.version == 2
    assert [c.name for c in active_categories(session)] == ["Journal", "VoiceIntake"]
    assert _edit(session, article, active=True).category.version == 3
    assert [c.name for c in active_categories(session)] == ["Article", "Journal", "VoiceIntake"]
    assert [(v.version, v.active) for v in _history(session, article)] == [(1, True), (2, False), (3, True)]


def test_save_without_changes_is_a_no_op(session: Session) -> None:
    journal = seed_category(session)
    updated_at = journal.updated_at
    result = _edit(
        session,
        journal,
        name=f"  {journal.name} ",
        description=f"{journal.description}\n",
        kind=journal.kind,
        active=True,
        change_note="ignored without a change",
    )
    assert (result.changed, result.flagged, result.category.version) == (False, 0, 1)
    assert journal.updated_at == updated_at
    assert len(_history(session, journal)) == 1
    assert _edit(session, journal).changed is False  # nothing passed at all


def test_edit_rejects_invalid_fields_and_leaves_the_category_alone(session: Session) -> None:
    journal = seed_category(session)
    for field, value in (("name", " "), ("name", "x" * 61), ("description", ""), ("kind", "folder")):
        with _error(ErrorCode.validation_error, field):
            _edit(session, journal, **{field: value})
    assert (journal.version, len(_history(session, journal))) == (1, 1)


def test_stale_version_rejected(session: Session) -> None:
    article = seed_category(session, "Article")
    _edit(session, article, description="v2")
    with _error(ErrorCode.stale_version, "expected_version"):
        edit_category(session, article.id, expected_version=1, edited_by=EDITOR, description="from a stale form")
    assert (article.version, article.description) == (2, "v2")
    assert len(_history(session, article)) == 2


def test_stale_version_wins_over_a_no_op(session: Session) -> None:
    article = seed_category(session, "Article")
    _edit(session, article, description="v2")
    with _error(ErrorCode.stale_version, "expected_version"):
        edit_category(session, article.id, expected_version=1, edited_by=EDITOR)


def test_edit_of_missing_category_is_not_found(session: Session) -> None:
    with _error(ErrorCode.not_found):
        edit_category(session, uuid.uuid4(), expected_version=1, edited_by=EDITOR, name="x")
    with _error(ErrorCode.not_found):
        get_category(session, uuid.uuid4())


def test_get_category_returns_the_row(session: Session) -> None:
    journal = seed_category(session)
    assert get_category(session, journal.id) is journal
    assert get_category(session, journal.id, for_update=True) is journal


def test_edit_sees_a_version_committed_by_another_session(session: Session, migrated_engine: Engine) -> None:
    """The row is re-read under the lock, so a stale copy in this session's identity map cannot win."""
    journal = seed_category(session)
    session.commit()
    with Session(migrated_engine) as other:
        _edit(other, get_category(other, journal.id), description="changed elsewhere")
        other.commit()
    assert journal.version == 1  # this session still holds the old state
    with _error(ErrorCode.stale_version, "expected_version"):
        _edit(session, journal, description="mine")
    assert journal.version == 2


def test_edit_locks_the_row(session: Session, migrated_engine: Engine) -> None:
    journal = seed_category(session)
    session.commit()
    _edit(session, journal, description="uncommitted edit holds the row lock")
    with Session(migrated_engine) as other:
        other.connection().exec_driver_sql("SET LOCAL lock_timeout = '300ms'")
        with pytest.raises(OperationalError, match="lock"):
            edit_category(other, journal.id, expected_version=1, edited_by=EDITOR, description="blocked")
    session.rollback()


# --- flagging -----------------------------------------------------------------------------------------------------


def test_edit_flags_pending_suggestions_made_with_an_older_version(session: Session) -> None:
    journal = seed_category(session)
    article = seed_category(session, "Article")
    make_pending_suggestion(session, journal)
    make_pending_suggestion(session, journal)
    make_pending_suggestion(session, article)
    assert count_flagged(session) == 0

    result = _edit(session, journal, description="Now with more detail.")

    assert result.flagged == 2
    assert (count_flagged(session), count_flagged(session, journal.id), count_flagged(session, article.id)) == (2, 2, 0)


def test_only_pending_suggestions_with_a_best_category_are_flagged(session: Session) -> None:
    journal = seed_category(session)
    fresh = make_pending_suggestion(session, journal)
    reviewed = make_pending_suggestion(session, journal)
    reviewed.status = SuggestionStatus.reviewed.value
    superseded = make_pending_suggestion(session, journal)
    superseded.status = SuggestionStatus.superseded.value
    proposal_only = make_suggestion(
        session,
        make_transcript(session, make_recording(session), TranscriptStatus.done),
        SuggestionStatus.pending,
        bucket=Bucket.new,
        proposed_category={"name": "x"},
    )
    session.flush()

    result = _edit(session, journal, kind="article")

    assert result.flagged == 1
    flagged_ids = set(session.scalars(select(TagSuggestion.id).where(flagged_condition())))
    assert flagged_ids == {fresh.id}
    assert proposal_only.id not in flagged_ids


def test_suggestion_made_with_the_current_version_is_not_flagged(session: Session) -> None:
    journal = seed_category(session)
    old = make_pending_suggestion(session, journal)
    _edit(session, journal, description="v2")
    current = make_pending_suggestion(session, journal)  # made after the edit, at version 2
    assert current.best_category_version == 2

    assert count_flagged(session) == 1
    assert count_flagged(session, journal.id) == 1
    assert set(session.scalars(select(TagSuggestion.id).where(flagged_condition()))) == {old.id}


def test_flag_count_grows_with_each_edit_until_the_suggestion_is_retagged(session: Session) -> None:
    journal = seed_category(session)
    make_pending_suggestion(session, journal)
    assert _edit(session, journal, description="v2").flagged == 1
    assert _edit(session, journal, description="v3").flagged == 1  # still the same suggestion, now two versions behind
    make_pending_suggestion(session, journal)  # a re-tag result at version 3
    assert count_flagged(session, journal.id) == 1


def test_no_op_save_flags_nothing_new(session: Session) -> None:
    journal = seed_category(session)
    make_pending_suggestion(session, journal)
    result = _edit(session, journal)
    assert (result.changed, result.flagged) == (False, 0)


def test_deactivating_flags_pending_suggestions_too(session: Session) -> None:
    journal = seed_category(session)
    make_pending_suggestion(session, journal)
    assert _edit(session, journal, active=False).flagged == 1


def test_flagged_condition_works_next_to_a_category_join(session: Session) -> None:
    journal = seed_category(session)
    make_pending_suggestion(session, journal)
    _edit(session, journal, description="v2")
    stmt = (
        select(Category.name)
        .join(TagSuggestion, TagSuggestion.best_category_id == Category.id)
        .where(flagged_condition())
    )
    assert session.scalars(stmt).all() == ["Journal"]


def test_accepting_a_flagged_suggestion_records_the_current_version(session: Session) -> None:
    journal = seed_category(session)
    suggestion = make_pending_suggestion(session, journal)
    _edit(session, journal, description="v2")
    review = make_review(session, suggestion, category=journal)
    assert (suggestion.best_category_version, review.final_category_version) == (1, 2)


# --- listings and counts --------------------------------------------------------------------------------------


def test_active_categories_ordered_by_lowercased_name(session: Session) -> None:
    _create(session, "zebra")
    _create(session, "Apple")
    hidden = _create(session, "aardvark")
    _edit(session, hidden, active=False)
    assert [c.name for c in active_categories(session)] == ["Apple", "Article", "Journal", "VoiceIntake", "zebra"]


def test_category_names_are_lowercased_and_include_inactive(session: Session) -> None:
    hidden = _create(session, "Hidden Box")
    _edit(session, hidden, active=False)
    assert category_names(session) == {"journal", "article", "voiceintake", "hidden box"}


def test_usage_counts_per_category(session: Session) -> None:
    journal = seed_category(session)
    article = seed_category(session, "Article")
    for _ in range(2):
        assign(session, make_recording(session), make_pending_suggestion(session, journal), journal)
    assign(session, make_recording(session), make_pending_suggestion(session, article), article)
    make_recording(session)  # unassigned
    assert usage_counts(session) == {journal.id: 2, article.id: 1}


def test_usage_counts_empty_when_nothing_is_assigned(session: Session) -> None:
    assert usage_counts(session) == {}


def test_usage_count_of_one_category(session: Session) -> None:
    journal = seed_category(session)
    article = seed_category(session, "Article")
    for _ in range(2):
        assign(session, make_recording(session), make_pending_suggestion(session, journal), journal)
    assign(session, make_recording(session), make_pending_suggestion(session, article), article)
    make_recording(session)  # unassigned
    assert (usage_count(session, journal.id), usage_count(session, article.id)) == (2, 1)
    assert usage_count(session, seed_category(session, "VoiceIntake").id) == 0
    assert usage_count(session, uuid.uuid4()) == 0


def test_get_versions_ordered_and_empty_for_unknown(session: Session) -> None:
    category = _create(session)
    _edit(session, category, description="two")
    _edit(session, category, description="three")
    assert [v.version for v in get_versions(session, category.id)] == [1, 2, 3]
    assert get_versions(session, uuid.uuid4()) == []
