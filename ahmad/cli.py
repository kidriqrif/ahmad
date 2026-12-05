"""`ahmad` command line."""

from __future__ import annotations

import asyncio
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from ahmad.core.doctor import run_checks
from ahmad.core.logfile import log_to

# sysexits EX_CONFIG: a setting is wrong, so restarting can't help
EX_CONFIG = 78

app = typer.Typer(add_completion=False, no_args_is_help=True)
console = Console()
Log = typer.Option(None, help="append output to this file")


@app.command()
def doctor() -> None:
    """Check every component and say what is broken."""
    results = run_checks()
    table = Table(title="ahmad doctor")
    for col in ("component", "status", "detail", "fix"):
        table.add_column(col)
    for c in results:
        table.add_row(c.name, "[green]ok[/]" if c.ok else "[red]broken[/]", c.detail, c.fix)
    console.print(table)
    raise typer.Exit(0 if all(c.ok for c in results) else 1)


@app.command()
def run(log: Path | None = Log) -> None:
    """Run the Ahmad core service: brains, policy and skills behind the named pipe."""
    from ahmad.core import win32
    from ahmad.core.config import Settings
    from ahmad.core.pipes import PipeTaken
    from ahmad.server import serve

    if log:
        log_to(log)
    s = Settings()
    if win32.account_sid(s.ahmad_owner) is None:
        typer.echo(f"ahmad core: AHMAD_OWNER {s.ahmad_owner!r} is not a user on this computer", err=True)
        raise typer.Exit(EX_CONFIG)
    try:
        asyncio.run(serve(s))
    except PipeTaken as e:
        typer.echo(f"ahmad core: {e}. Is another core running?", err=True)
        raise typer.Exit(1) from e


@app.command()
def hear(
    transcript: str, verified: bool = typer.Option(False, help="treat the speaker as the owner")
) -> None:
    """Developer harness: feed one transcript through Ahmad and print what it would say."""
    from ahmad.assistant import Assistant
    from ahmad.core.config import Settings
    from ahmad.core.store import open_store

    s = Settings()

    async def go() -> None:
        a = Assistant(s, open_store(s.db_path))
        async for line in a.hear(transcript, verified=verified):
            typer.echo(line)

    asyncio.run(go())


if __name__ == "__main__":
    app()
