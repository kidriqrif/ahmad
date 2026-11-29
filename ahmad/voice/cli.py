"""`ahmad-voice`: the owner's voice frontend for Ahmad."""

from __future__ import annotations

import asyncio

import typer

from ahmad.voice.client import CoreClient

app = typer.Typer(add_completion=False, no_args_is_help=True)


@app.command()
def send(text: str) -> None:
    """Developer tool: send one transcript to the running core and print what Ahmad says."""

    async def go() -> None:
        c = CoreClient()
        await c.connect()
        async for line in c.ask(text):
            typer.echo(line)
        await c.close()

    asyncio.run(go())
