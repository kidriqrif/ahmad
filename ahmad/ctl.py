"""`ahmadctl`: the gate every Level 2 / Level 3 action must pass through (implemented in Phase 1)."""

from __future__ import annotations

import typer

app = typer.Typer(add_completion=False, no_args_is_help=True)


@app.command()
def version() -> None:
    """Print the ahmadctl version."""
    typer.echo("ahmadctl 0.0.1")
