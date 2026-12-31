# SPDX-License-Identifier: AGPL-3.0-or-later
"""One real classification through the worker's own graph and chat model (task 7.8). Calls the Claude API.

    ANTHROPIC_API_KEY=... uv run pytest -m llm tests/live/test_live_llm_smoke.py

It is not part of `make check` or the default run (`llm` is excluded in `pyproject.toml`) and skips itself without
`ANTHROPIC_API_KEY`. It does not touch the Compose stack or a database: the categories are fixed here. It uses
`create_classifier`, so it checks what the worker sends (model, `max_tokens`, structured output) against the
real API, which the mocked tests cannot.
"""

import os
import uuid

import pytest

from voiceintake.config import Settings
from voiceintake.db.models import RESERVED_NAMES
from voiceintake.tagging.graph import ClassifierInput
from voiceintake.tagging.schema import CategoryOption
from voiceintake.worker.tag import create_classifier

pytestmark = [
    pytest.mark.llm,
    pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="ANTHROPIC_API_KEY is not set"),
]

JOURNAL = CategoryOption(uuid.UUID(int=1), 1, "Journal", "journal", "Personal diary entries about my day and feelings.")
ARTICLE = CategoryOption(uuid.UUID(int=2), 1, "Article", "article", "Ideas and drafts for blog posts or articles.")
VOICEINTAKE = CategoryOption(
    uuid.UUID(int=3), 1, "VoiceIntake", "project", "Requirements, feature ideas and plans for the VoiceIntake project."
)
TEXT = (
    "Okay so a feature idea for VoiceIntake: when I change a category description I want a button that re-tags "
    "every pending note that was classified with the old text, so I do not have to redo them one at a time."
)


def test_one_real_classification() -> None:
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]  # the key comes from the environment
    result = create_classifier(settings).run(
        ClassifierInput(
            transcript_text=TEXT,
            folder_hint="Thoughts",
            categories=[JOURNAL, ARTICLE, VOICEINTAKE],
            existing_names={"journal", "article", "voiceintake"},
            reserved_names=RESERVED_NAMES,
            n_chars=settings.TAG_N_CHARS,
            provider=settings.LLM_PROVIDER,
            model=settings.LLM_MODEL,
        )
    )
    assert result.best_category_id in {JOURNAL.id, ARTICLE.id, VOICEINTAKE.id}
    assert 0.0 <= result.confidence <= 1.0
    assert result.bucket in {"high", "low", "new"}
    assert result.rationale
    assert result.input_tokens > 0 and result.output_tokens > 0
    assert len(result.input_sha256) == 64
    assert (result.provider, result.model) == (settings.LLM_PROVIDER, settings.LLM_MODEL)
