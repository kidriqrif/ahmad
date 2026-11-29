"""`ahmad` command line."""

from __future__ import annotations

import asyncio

import typer
from rich.console import Console
from rich.table import Table

from ahmad.core.doctor import run_checks

# sysexits EX_CONFIG: the unit's RestartPreventExitStatus, so config errors don't restart-loop
EX_CONFIG = 78

app = typer.Typer(add_completion=False, no_args_is_help=True)
console = Console()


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
def run() -> None:
    """Run the Ahmad core service: brains, policy and skills behind /run/ahmad/core.sock."""
    from ahmad.core.config import Settings
    from ahmad.server import serve

    s = Settings()
    if not s.ahmad_ipc_dir.is_dir():
        console.print(f"ahmad core: {s.ahmad_ipc_dir} is missing (sudo ahmad-root-setup.sh user)")
        raise typer.Exit(EX_CONFIG)
    asyncio.run(serve(s))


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
