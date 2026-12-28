"""`ahmadctl`: how something other than the owner's voice asks Ahmad to act, such as Claude's shell in a
later phase. Every request goes through the same policy gate, and is always treated as untrusted."""

from __future__ import annotations

import asyncio

import typer

from ahmad import intents, skills
from ahmad.assistant import Assistant
from ahmad.brains import is_private
from ahmad.core.config import Settings
from ahmad.core.store import audit, open_store
from ahmad.policy import Action

# sysexits
EX_USAGE = 64
EX_UNAVAILABLE = 69
EX_TEMPFAIL = 75
EX_NOPERM = 77
EXIT = {
    "ran": 0,
    "failed": 1,
    "halted": EX_NOPERM,
    "needs_approval": EX_TEMPFAIL,
    "unavailable": EX_UNAVAILABLE,
}
# Not through here: the caller may be a remote brain, which gets neither the owner's notes, the reminder
# list, the brief (it counts reminders and to-dos) nor anything about the owner's mail, and cancelling every
# reminder can't be undone. Adding a note is out too: only core writes those files, so two processes can't
# drop each other's lines.
WITHHELD = {
    "self.note",
    "read.notes",
    "organise.notes",
    "read.reminders",
    "organise.reminders",
    "read.brief",
    "read.email",
    "draft",
    "read.calendar",
}

app = typer.Typer(add_completion=False, no_args_is_help=True)
Kind = typer.Argument("", help="a policy kind, such as self.reminder")
Words = typer.Argument(None, help="the request, as you'd say it to Ahmad")


@app.command()
def version() -> None:
    """Print the ahmadctl version."""
    typer.echo("ahmadctl 0.0.1")


async def submit(a: Assistant, kind: str, text: str) -> tuple[int, str]:
    """The exit code and what to print. The words are read by the same parser as a spoken request, so a
    caller can't hand a handler fields of its own, or describe one action to the owner and queue another."""
    if not kind:
        return EX_USAGE, "usage: ahmadctl request KIND WORDS..."
    if kind in WITHHELD:
        audit(a.conn, "ahmadctl", kind, "refused_private")
        return EX_NOPERM, "ahmadctl doesn't touch the owner's notes, or read out or cancel reminders."
    action = Action(kind)  # a kind nobody handles: the gate refuses it and records that it was asked
    if kind in a.gate.handlers:
        said = intents.normalise(text)
        if kind == "read.web" and is_private(said):
            audit(a.conn, "ahmadctl", kind, "refused_private")
            return EX_NOPERM, "That search looks private, so it doesn't go to the web."
        action = skills.match(said, raw=text)
        if action is None or action.kind != kind:
            return EX_USAGE, f"Those words don't ask for {kind}. Phrase it the way you'd say it to Ahmad."
    if skills.owners_word(action):
        audit(a.conn, "ahmadctl", kind, "refused_private")
        return EX_NOPERM, "ahmadctl doesn't turn on what sends the owner's notes to a model."
    if action.details.get("call"):  # the caller may be a remote brain: it does not get to ring the owner
        audit(a.conn, "ahmadctl", kind, "refused_private")
        return EX_NOPERM, "ahmadctl doesn't make the phone ring."
    if action.details.get("repeat"):  # it could not cancel what it planted
        audit(a.conn, "ahmadctl", kind, "refused_private")
        return EX_NOPERM, "ahmadctl doesn't set reminders that repeat."
    action.provenance = "untrusted"
    out = await a.gate.run(action, actor="ahmadctl")
    if out.status == "needs_approval":
        # shortcut: core doesn't announce what is queued here; the owner hears it on asking "what's waiting".
        # Have core watch for new approvals when something calls this unattended.
        return EXIT[out.status], str(out.approval)
    return EXIT[out.status], out.text


@app.command(context_settings={"ignore_unknown_options": True})
def request(kind: str = Kind, words: list[str] | None = Words) -> None:
    """Submit one action to the policy gate, as untrusted.

    Exit codes: 0 ran, 1 failed, 64 not understood, 69 nothing handles that kind,
    75 waiting for the owner's okay (prints the approval id), 77 refused.
    """
    s = Settings()
    conn = open_store(s.db_path)
    try:
        code, message = asyncio.run(submit(Assistant(s, conn), kind, " ".join(words or [])))
    finally:
        conn.close()
    typer.echo(message, err=code not in (0, EX_TEMPFAIL))
    raise typer.Exit(code)


if __name__ == "__main__":
    app()
