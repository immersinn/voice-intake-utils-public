# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi status`: the same counts as `GET /api/stats`, plus the failed recordings."""

import typer
from sqlalchemy.exc import SQLAlchemyError

from voiceintake.db.session import session_scope
from voiceintake.stats import Stats, compute_stats, failed_recordings


def _section(title: str, counts: dict[str, int]) -> list[str]:
    lines = [title]
    lines += [f"  {name:<22}{count:>6}" for name, count in counts.items()] or ["  (none)"]
    return lines


def render(stats: Stats) -> list[str]:
    lines = _section("Pipeline stages", stats.pipeline_stages)
    lines += _section("Transfer states", stats.transfer_states)
    lines += _section("Error codes", stats.error_codes)
    lines += _section("Pending suggestions", stats.buckets)
    lines.append(f"Active jobs: {stats.active_jobs}")
    return lines


def status() -> None:
    """Print per-stage counts and failed recordings."""
    try:
        with session_scope() as session:
            stats = compute_stats(session)
            failed = failed_recordings(session)
    except SQLAlchemyError as exc:
        typer.echo(f"database unavailable: {type(exc).__name__}", err=True)
        raise typer.Exit(code=1) from exc
    for line in render(stats):
        typer.echo(line)
    typer.echo("Failed recordings")
    if not failed:
        typer.echo("  (none)")
    for rec in failed:
        typer.echo(f"  {rec.id}  {rec.original_name}  {rec.error_code or '-'}  {rec.error_message or ''}".rstrip())
