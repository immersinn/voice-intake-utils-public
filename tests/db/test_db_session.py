# SPDX-License-Identifier: AGPL-3.0-or-later
import pytest
from sqlalchemy import text

from voiceintake.db.session import get_engine, get_session_factory, make_engine, session_scope


def test_engine_cached_per_url(db_url: str) -> None:
    assert get_engine(db_url) is get_engine(db_url)
    assert make_engine(db_url) is not get_engine(db_url)


def test_default_url_from_settings(settings) -> None:  # noqa: ANN001
    assert str(get_engine().url) == str(get_engine(settings.database_url).url)


def test_session_factory_does_not_expire(db_url: str, migrated_engine) -> None:  # noqa: ANN001
    with get_session_factory(db_url)() as s:
        assert s.execute(text("select 1")).scalar() == 1
        assert s.bind is not None


def test_session_scope_commit_and_rollback(db_url: str, migrated_engine, session) -> None:  # noqa: ANN001
    with session_scope(db_url) as s:
        s.execute(text("update categories set description = 'changed' where name = 'Journal'"))
    assert session.execute(text("select description from categories where name = 'Journal'")).scalar() == "changed"
    with pytest.raises(RuntimeError), session_scope(db_url) as s:
        s.execute(text("update categories set description = 'again' where name = 'Journal'"))
        raise RuntimeError
    session.rollback()
    assert session.execute(text("select description from categories where name = 'Journal'")).scalar() == "changed"
