# SPDX-License-Identifier: AGPL-3.0-or-later
"""Classifier failures the worker maps to job error codes (design D5, D18)."""

from typing import Any, ClassVar

from voiceintake.db.enums import ErrorCode


class LlmAuthError(Exception):
    """The provider rejected the credentials, or none are configured. Never retried: the job fails with `auth_error`.

    `input_tokens` and `output_tokens` are the usage of the model calls that completed before the rejection (a repair
    call can be rejected after the first call succeeded); they were paid for, so the worker still counts them."""

    error_code: ClassVar[str] = ErrorCode.auth_error.value

    def __init__(self, *args: object, input_tokens: int = 0, output_tokens: int = 0) -> None:
        super().__init__(*args)
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class LlmUnavailable(Exception):
    """Transport retries (429, 5xx, timeouts, connection errors) are used up. The worker requeues the job with backoff
    under `JOB_MAX_ATTEMPTS` and finally fails it with `llm_unavailable`.

    `input_tokens` and `output_tokens` are the usage of the model calls that completed before the transport gave out
    (the first call can be invalid and its repair call hit a 529); they were paid for, so the worker still counts
    them."""

    error_code: ClassVar[str] = ErrorCode.llm_unavailable.value

    def __init__(self, *args: object, input_tokens: int = 0, output_tokens: int = 0) -> None:
        super().__init__(*args)
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class InvalidOutput(Exception):
    """The output was still invalid after `max_repairs` repairs. The job fails with `invalid_output` and the worker
    stores `validation_log` in `jobs.last_error`. Usage and the input hash are kept for the job record."""

    error_code: ClassVar[str] = ErrorCode.invalid_output.value

    def __init__(
        self,
        validation_log: list[dict[str, Any]],
        *,
        repair_attempts: int,
        input_tokens: int,
        output_tokens: int,
        input_sha256: str,
    ) -> None:
        codes = sorted({error["code"] for entry in validation_log for error in entry["errors"]})
        super().__init__(f"output still invalid after {repair_attempts} repair attempt(s): {', '.join(codes)}")
        self.validation_log = validation_log
        self.repair_attempts = repair_attempts
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.input_sha256 = input_sha256
