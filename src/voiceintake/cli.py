# SPDX-License-Identifier: AGPL-3.0-or-later
"""The `vi` command line.

Commands are implemented next to the package they belong to and registered here, so each package owns its own
command module: `transfer.commands` (transfer, backfill, archive-map), `api.cli` (status) and
`worker.commands` (transcribe, tag).
"""

import json

import typer

from voiceintake import __version__
from voiceintake.api.cli import status
from voiceintake.compare.commands import compare_app
from voiceintake.config import get_settings
from voiceintake.transfer.commands import archive_map, backfill, transfer
from voiceintake.worker.commands import tag, transcribe

app = typer.Typer(name="vi", help="VoiceIntake command line.", no_args_is_help=True)


@app.callback()
def main() -> None:
    """VoiceIntake command line."""


@app.command()
def version() -> None:
    """Print the version."""
    typer.echo(__version__)


@app.command()
def config() -> None:
    """Print the effective non-secret settings as JSON."""
    typer.echo(json.dumps(get_settings().public_dict(), indent=2))


app.command("transfer")(transfer)
app.command("backfill")(backfill)
app.command("archive-map")(archive_map)
app.command("status")(status)
app.command("transcribe")(transcribe)
app.command("tag")(tag)
app.add_typer(compare_app, name="compare")
