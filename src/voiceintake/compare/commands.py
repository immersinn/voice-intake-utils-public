# SPDX-License-Identifier: AGPL-3.0-or-later
"""The `vi compare` command group (design D12).

Imports no `compare`-extra library, so it loads in the production `vi-py` image; the heavy libraries load only inside
`fetch.default_hub` and the engine adapters.
"""

from pathlib import Path
from typing import Annotated

import typer

from voiceintake.compare import fetch, paths, registry
from voiceintake.compare.adjudicate import apply_review_command
from voiceintake.compare.clips import clips_command
from voiceintake.compare.errors import EXIT_OK, EXIT_SOME_FAILED, SEED_NOT_FOUND, CompareError
from voiceintake.compare.evaluate import metrics_command
from voiceintake.compare.report import report_command
from voiceintake.compare.review import review_files_command
from voiceintake.compare.run import run_command
from voiceintake.compare.sample import sample_command
from voiceintake.compare.signals import signals_command
from voiceintake.compare.tag import tag_command

compare_app = typer.Typer(
    name="compare", help="Compare transcription models on a sample of recordings.", no_args_is_help=True
)

MODELS_HELP = "Comma-separated model keys (default: the registry's default set)."
SHORT_REVISION = 12


def _refuse(exc: CompareError) -> typer.Exit:
    typer.echo(str(exc), err=True)
    return typer.Exit(code=exc.exit_code)


def _table(rows: list[tuple[str, ...]]) -> str:
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip() for row in rows
    )


@compare_app.command("models")
def models_command() -> None:
    """List the registry: key, family, repository, revision, licence and whether the snapshot is cached."""
    cache_root = paths.model_cache_root()
    baseline = registry.baseline_entry()
    rows: list[tuple[str, ...]] = [("KEY", "FAMILY", "REPO", "REVISION", "LICENCE", "CACHED")]
    rows.append((baseline.key, baseline.family, baseline.repo, baseline.model_version, baseline.licence, "baseline"))
    for entry in registry.CANDIDATES:
        cached = "yes" if fetch.is_cached(entry, cache_root) else "no"
        rows.append((entry.key, entry.family, entry.repo, entry.revision[:SHORT_REVISION], entry.licence, cached))
    typer.echo(_table(rows))


@compare_app.command("fetch-models")
def fetch_models_command(
    models: Annotated[str | None, typer.Option("--models", help=MODELS_HELP)] = None,
    seed_from: Annotated[
        Path | None,
        typer.Option("--seed-from", help="Copy snapshots at a registry revision from this folder before downloading."),
    ] = None,
) -> None:
    """Download, verify and mark the pinned snapshots (network), and the pinned Silero VAD file."""
    try:
        entries = registry.select_models(registry.parse_models_option(models))
        if seed_from is not None and not seed_from.is_dir():
            raise CompareError(SEED_NOT_FOUND, f"--seed-from {seed_from} is not a directory")
        report = fetch.fetch_models(entries, paths.model_cache_root(), seed_from=seed_from)
    except CompareError as exc:
        raise _refuse(exc) from exc
    for note in report.ignored:
        typer.echo(f"seed: ignored {note}")
    for item in [*report.models, *([report.vad] if report.vad else [])]:
        typer.echo(f"{item.key}: {item.status}" + (f" ({item.detail})" if item.detail else ""))
    raise typer.Exit(code=EXIT_SOME_FAILED if report.failed else EXIT_OK)


compare_app.command("sample")(sample_command)
compare_app.command("run")(run_command)
compare_app.command("metrics")(metrics_command)
compare_app.command("review-files")(review_files_command)
compare_app.command("clips")(clips_command)
compare_app.command("apply-review")(apply_review_command)
compare_app.command("tag")(tag_command)
compare_app.command("signals")(signals_command)
compare_app.command("report")(report_command)
