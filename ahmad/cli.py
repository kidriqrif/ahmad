"""`ahmad` command line."""

from __future__ import annotations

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
    """Run the Ahmad core service (filled in from Phase 1)."""
    console.print("ahmad core: not implemented yet (Phase 1)")
    raise typer.Exit(EX_CONFIG)
