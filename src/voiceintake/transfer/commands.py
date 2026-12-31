# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi transfer`, `vi backfill` and `vi archive-map` (tasks 4.4 to 4.6)."""

import logging
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from voiceintake.config import get_settings
from voiceintake.db.enums import ErrorCode, TransferRunStatus, Trigger
from voiceintake.db.session import get_engine, get_session_factory
from voiceintake.telemetry import SERVICE_CLI, get_tracer, init_telemetry, record_error, shutdown_telemetry
from voiceintake.transfer.backfill import run_backfill
from voiceintake.transfer.device import DeviceInfo, DeviceNotFoundError, locate_device, open_device
from voiceintake.transfer.manifest import render_csv, render_table, rows
from voiceintake.transfer.run import run_transfer

log = logging.getLogger(__name__)

_EXIT_CODES = {
    TransferRunStatus.succeeded: 0,
    TransferRunStatus.partial: 2,
    TransferRunStatus.failed: 1,
    TransferRunStatus.aborted: 1,
}


def _db_unreachable(exc: Exception) -> typer.Exit:
    log.error("db_error: database unreachable: %s", exc)
    typer.echo(f"{ErrorCode.db_error.value}: database unreachable: {exc}", err=True)
    return typer.Exit(code=1)


def _check_db() -> None:
    """Fail fast, before the device is touched (design D10e)."""
    with get_tracer(__name__).start_as_current_span("cli.db_check") as span:
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
        except SQLAlchemyError as exc:
            record_error(span, ErrorCode.db_error.value, exc)
            raise _db_unreachable(exc) from exc


def transfer(
    device: Annotated[Path | None, typer.Option("--device", help="Mount path of the recorder.")] = None,
    trigger: Annotated[Trigger, typer.Option("--trigger", help="Who started the run.")] = Trigger.cli,
) -> None:
    """Run one transfer from the recorder: copy, verify, archive."""
    settings = get_settings()
    init_telemetry(SERVICE_CLI, settings)
    try:
        _check_db()
        info: DeviceInfo | None
        try:
            info = open_device(device, settings) if device is not None else locate_device(settings)
        except DeviceNotFoundError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
        if info is None:
            typer.echo(
                f"recorder {settings.DEVICE_LABEL!r} not found under {settings.DEVICE_MOUNT_ROOT}; use --device PATH",
                err=True,
            )
            raise typer.Exit(code=1)
        try:
            run = run_transfer(info, trigger=trigger, settings=settings, session_factory=get_session_factory())
        except SQLAlchemyError as exc:
            raise _db_unreachable(exc) from exc
        if run is None:
            typer.echo("run in progress")
            raise typer.Exit(code=0)
        status = TransferRunStatus(run.status)
        typer.echo(
            f"transfer {status.value}: discovered={run.discovered} copied={run.copied} duplicates={run.duplicates} "
            f"failed={run.failed} archived={run.archived} archive_failed={run.archive_failed}"
        )
        raise typer.Exit(code=_EXIT_CODES[status])
    finally:
        shutdown_telemetry()


def backfill(directory: Annotated[Path, typer.Argument(help="Directory with existing audio files.")]) -> None:
    """Register existing audio files and transcripts (one-time, idempotent)."""
    settings = get_settings()
    init_telemetry(SERVICE_CLI, settings)
    try:
        if not directory.is_dir():
            typer.echo(f"{directory} is not a directory", err=True)
            raise typer.Exit(code=1)
        _check_db()
        result = run_backfill(directory, settings=settings, session_factory=get_session_factory())
        typer.echo(
            f"backfill: registered={result.registered} skipped={result.skipped} "
            f"transcripts_imported={result.transcripts_imported}"
        )
    finally:
        shutdown_telemetry()


def archive_map(
    csv: Annotated[bool, typer.Option("--csv", help="Print CSV identical to the manifest.")] = False,
) -> None:
    """Print the recording ID to original name mapping."""
    settings = get_settings()
    init_telemetry(SERVICE_CLI, settings)
    try:
        _check_db()
        with get_session_factory()() as session:
            data = rows(session)
        typer.echo(render_csv(data) if csv else render_table(data), nl=not csv)
    finally:
        shutdown_telemetry()
