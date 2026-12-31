# SPDX-License-Identifier: AGPL-3.0-or-later
"""The live suite's guard: no write-capable `vi transcribe` flag runs on the live stack (round 10 F2). Fail closed: a
throwaway stack needs the VI_LIVE_THROWAWAY marker and a Compose project that is set and not the live one."""

import pytest
from live.stack import check_vi_args, is_throwaway

WRITE_ARGS = [
    ("transcribe", "--pending"),
    ("transcribe", "--recording", "00000000-0000-0000-0000-000000000000"),
    ("transcribe", "--recording=00000000-0000-0000-0000-000000000000"),
    ("transcribe", "--outdated"),
    ("transcribe", "--pending", "--recording", "x"),
]
READ_ARGS = [("transcribe",), ("transcribe", "--pendin"), ("status",)]


@pytest.mark.parametrize(
    ("project", "flag", "expected"),
    [
        ("voiceintake", None, False),  # the live stack
        (None, None, False),  # no project set: the default, live
        ("voiceintake", "1", False),  # marker but the live project
        ("voiceintake_x", "1", False),  # a name the script refuses as live
        (None, "1", False),  # marker but no project
        ("voiceintake-uat", None, False),  # throwaway project, no marker
        ("voiceintake-uat", "0", False),
        ("voiceintake-uat", "1", True),
    ],
)
def test_throwaway_needs_the_marker_and_another_project(project: str | None, flag: str | None, expected: bool) -> None:
    assert is_throwaway(project, flag) is expected


@pytest.mark.parametrize("args", WRITE_ARGS)
def test_write_flags_are_refused_unless_throwaway(args: tuple[str, ...]) -> None:
    reason = check_vi_args(args, False)
    assert reason is not None and "throwaway" in reason
    assert check_vi_args(args, True) is None


@pytest.mark.parametrize("args", READ_ARGS)
def test_read_only_invocations_are_allowed_anywhere(args: tuple[str, ...]) -> None:
    assert check_vi_args(args, False) is None
    assert check_vi_args(args, True) is None
