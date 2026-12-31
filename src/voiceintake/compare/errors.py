# SPDX-License-Identifier: AGPL-3.0-or-later
"""Error codes and exit codes of the `vi compare` commands (design D12)."""

EXIT_OK = 0
EXIT_SOME_FAILED = (
    1  # `run`: some pairs failed; `fetch-models`: a download failed; `tag`: a completed run with failures
)
EXIT_USAGE = 2  # usage error, unmet precondition or unexpected error: refused or stopped, no output written

# Codes that refuse a command (exit 2) or mark one (model, recording) pair as failed (recorded in run.json).
MODEL_NOT_CACHED = "model_not_cached"
UNKNOWN_MODEL = "unknown_model"
TOO_MANY_MODELS = "too_many_models"
NO_BASELINE = "no_baseline_transcript"
NO_COMPARISONS_DIR = "comparisons_dir_missing"
RUN_NOT_FOUND = "run_not_found"
SAMPLE_INVALID = "sample_invalid"
RUN_ALREADY_STARTED = "run_already_started"
RUN_PARAMS_CHANGED = "run_params_changed"
CUT_TOO_LONG = "cut_too_long"
DECODE_ERROR = "decode_error"
AUDIO_CHANGED = "audio_changed"
ENGINE_ERROR = "engine_error"
DOWNLOAD_FAILED = "download_failed"
SEED_NOT_FOUND = "seed_not_found"
RUN_NOT_STARTED = "run_not_started"  # `metrics`: run.json is missing, unreadable or has no pair statuses
NO_COMPLETE_RECORDINGS = "no_complete_recordings"  # `metrics`: no recording has every model done and readable
MANIFEST_INVALID = "manifest_invalid"  # run.json names another run; `tag`: a model key is not a folder name
SPANS_MISSING = "spans_missing"  # `review-files`: spans.jsonl or metrics.json is unusable
REVIEW_INVALID = "review_invalid"  # `clips`, `apply-review`: a review file is missing, ungraded or unparseable
VERDICTS_INVALID = (
    "verdicts_invalid"  # `report`: verdicts.jsonl unreadable or disagrees with spans.jsonl (incl. `span_sha256`)
)
REVIEW_INCOMPLETE = "review_incomplete"  # `report`: a graded span has no verdict (no apply-review yet, or it is stale)
KEY_INVALID = "key_invalid"  # `apply-review`: key.json is missing, unreadable or does not cover a file's labels

# `tag`: refusals (exit 2) and per-item codes (exit 1 after the others)
CLASSIFIER_UNAVAILABLE = "classifier_unavailable"  # the provider does not know the version's model or provider
LLM_AUTH_FAILED = "llm_auth_failed"  # credentials missing or rejected
SCHEMA_VERSION_CHANGED = "schema_version_changed"  # a classifier version's schema is not the current classifier schema
NO_HYPOTHESIS = "no_hypothesis"  # a pair that is not done, or whose hypothesis is unusable
INPUT_MISMATCH = "input_mismatch"  # the rebuilt baseline input does not hash to `input_sha256`, or cannot be rebuilt
NO_INPUT_HASH = "no_input_hash"  # the reviewed suggestion has no `input_sha256`
LLM_UNAVAILABLE = "llm_unavailable"  # a repeat: transport retries used up
INVALID_OUTPUT = "invalid_output"  # a repeat: output still invalid after the last repair
PROVIDER_ERROR = "provider_error"  # a repeat: an error from the provider (an HTTP status or a langchain model error)
# the run stops (exit 2): two recordings in a row whose every call ended in `provider_error` or `llm_unavailable`
PROVIDER_FAILING = "provider_failing"
BASELINE_COPY_MISMATCH = "baseline_copy_mismatch"  # skip reason: the baseline's hypothesis copy is missing, unusable or
# not the production transcript's text


class CompareError(Exception):
    """A refusal or failure with a stable error code. The message never contains transcript text."""

    def __init__(self, code: str, message: str, exit_code: int = EXIT_USAGE) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"
