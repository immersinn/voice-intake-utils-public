# SPDX-License-Identifier: AGPL-3.0-or-later
"""Prompt template and message rendering (design D5).

The first-call messages are a pure function of the stored classifier version (`prompt_template`, `n_chars`,
`category_snapshot`), the recording's folder hint and the transcript text. Nothing here reads live categories or
settings, so an evaluation can rebuild the exact input and check it against `tag_suggestions.input_sha256`
(round 11 Q3). Changing `PROMPT_TEMPLATE` changes the classifier fingerprint, so it creates a new classifier version.
"""

import hashlib
import json
import re
from collections.abc import Sequence
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from voiceintake.tagging.schema import CategoryOption
from voiceintake.tagging.validator import ValidationIssue

# One stored text: a system part and a user part, each opened by a marker line. Placeholders are filled in a single
# pass by `render_messages`, so text inserted for one placeholder is never scanned for another.
PROMPT_TEMPLATE = """\
=== SYSTEM ===
You sort personal voice notes into the user's categories. The notes are speech-to-text transcripts: expect missing \
punctuation, mis-heard words and false starts. You see only the first {n_chars} characters of each transcript.

Categories (refer to them only by these keys):
{categories}

Rules:
- best_existing: the single most likely category from the list, by key (for example C1), with a confidence between 0 \
and 1. Always choose one, even when none fits well; lower the confidence instead of guessing high. "No category" is \
not an answer.
- alternatives: other plausible categories from the list, each with a key and a confidence. They must differ from \
best_existing and from each other, and none may be more confident than best_existing. Leave the list empty if there \
are none.
- new_category: propose one only when the note clearly belongs to a topic that no listed category covers and more \
notes on that topic are likely. Give it a specific name of at most 60 characters (never a catch-all such as Other, \
Misc or General), a kind (journal, article or project), a one-sentence description and a short rationale. Otherwise \
leave it null.
- The source folder name is only a weak hint about where the recorder filed the note. The transcript decides.
- rationale: one or two sentences on why best_existing fits. Do not quote the transcript at length.
=== USER ===
Source folder (weak hint only): {folder_hint}

Transcript:
{transcript}
"""

_MARKER = re.compile(r"^=== (SYSTEM|USER) ===$", re.MULTILINE)
_PLACEHOLDER = re.compile(r"\{(n_chars|categories|folder_hint|transcript)\}")
_ROLES = {"system": "system", "human": "user", "ai": "assistant"}
NO_FOLDER = "unknown"


def transcript_text(payload: dict[str, Any]) -> str:
    """The transcript's text from its JSON sidecar: segment texts, whitespace collapsed, joined by single spaces."""
    pieces = (seg.get("text") for seg in payload.get("segments") or [])
    return " ".join(" ".join(str(piece) for piece in pieces if isinstance(piece, str)).split())


def excerpt(text: str, n_chars: int) -> str:
    """The first `n_chars` characters of `text`: what the model sees and what the reviewer is shown."""
    return text[:n_chars]


def assign_keys(categories: Sequence[CategoryOption]) -> list[tuple[str, CategoryOption]]:
    """Per-request keys `C1`…`Cn`, in the order given."""
    return [(f"C{number}", category) for number, category in enumerate(categories, start=1)]


def category_snapshot(keyed: Sequence[tuple[str, CategoryOption]]) -> list[dict[str, Any]]:
    """The JSON-serialisable snapshot stored in `classifier_versions.category_snapshot`, in key order."""
    return [
        {
            "key": key,
            "category_id": str(category.id),
            "version": category.version,
            "name": category.name,
            "kind": category.kind,
            "description": category.description,
        }
        for key, category in keyed
    ]


def split_template(prompt_template: str) -> tuple[str, str]:
    """Split a stored template into its system and user parts."""
    markers = list(_MARKER.finditer(prompt_template))
    if [m.group(1) for m in markers] != ["SYSTEM", "USER"] or prompt_template[: markers[0].start()].strip():
        raise ValueError("prompt template must be a '=== SYSTEM ===' part followed by a '=== USER ===' part")
    system = prompt_template[markers[0].end() : markers[1].start()]
    user = prompt_template[markers[1].end() :]
    return system.strip("\n"), user.strip("\n")


def _fill(part: str, values: dict[str, str]) -> str:
    return _PLACEHOLDER.sub(lambda match: values[match.group(1)], part)


def render_messages(
    prompt_template: str,
    n_chars: int,
    category_snapshot: Sequence[dict[str, Any]],
    folder_hint: str | None,
    transcript_text: str,
) -> list[BaseMessage]:
    """System and user messages of the first model call. `transcript_text` is cut to `n_chars` here."""
    categories = "\n".join(
        f"{c['key']}: {c['name']} ({c['kind']}) — {' '.join(str(c['description']).split())}" for c in category_snapshot
    )
    values = {
        "n_chars": str(n_chars),
        "categories": categories,
        "folder_hint": (folder_hint or "").strip() or NO_FOLDER,
        "transcript": excerpt(transcript_text, n_chars),
    }
    system, user = split_template(prompt_template)
    return [SystemMessage(content=_fill(system, values)), HumanMessage(content=_fill(user, values))]


def input_sha256(messages: Sequence[BaseMessage]) -> str:
    """sha256 over the messages as role and content pairs: the text-free fingerprint of one model input."""
    rendered = [{"role": _ROLES.get(message.type, message.type), "content": message.content} for message in messages]
    text = json.dumps(rendered, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def repair_request(issues: Sequence[ValidationIssue]) -> str:
    """The human message of a repair: each error with its code, message and valid options, then the ask."""
    lines = ["Your previous answer failed validation:"]
    for number, issue in enumerate(issues, start=1):
        lines.append(f"{number}. {issue.code}: {issue.message}")
        if issue.options:
            lines.append(f"   Valid options: {', '.join(issue.options)}")
    lines.append("Give a corrected answer in the same format that fixes every error above.")
    return "\n".join(lines)


def echo_message(raw: BaseMessage) -> AIMessage:
    """The model's previous output as a plain assistant message, for the repair conversation."""
    return AIMessage(content=raw.text or "(empty answer)")
