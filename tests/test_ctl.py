"""`ahmadctl request`: one more way into the gate, and a less trusted one."""

import json

import pytest
from typer.testing import CliRunner

from ahmad import ctl
from ahmad.assistant import Assistant
from ahmad.core.store import set_state


@pytest.fixture
def ahmad(settings, conn, brains):
    return Assistant(settings, conn, brains)


def rows(conn, table):
    return conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()  # noqa: S608 (fixed names)


async def test_a_request_runs_through_the_gate_and_is_audited(ahmad, conn):
    code, said = await ctl.submit(ahmad, "self.reminder", "remind me in 10 minutes to stretch")
    assert code == 0 and "stretch" in said
    assert [r["text"] for r in rows(conn, "reminders")] == ["Reminder: stretch."]
    last = rows(conn, "audit")[-1]
    assert (last["actor"], last["kind"], last["decision"]) == ("ahmadctl", "self.reminder", "ran")


async def test_a_queued_request_prints_its_id_and_runs_only_once_approved(ahmad, conn):
    (ahmad.s.ahmad_home / "autonomy.yaml").write_text(
        "rules:\n- {said: ask about reminders, kind: self.reminder, level: 3}\n", encoding="utf-8"
    )
    code, said = await ctl.submit(ahmad, "self.reminder", "remind me in 10 minutes to stretch")
    (queued,) = rows(conn, "approvals")
    assert (code, said) == (ctl.EX_TEMPFAIL, str(queued["id"]))
    assert json.loads(queued["action"])["provenance"] == "untrusted"
    assert not rows(conn, "reminders")
    assert (await ahmad.gate.approve(queued["id"])).status == "ran"
    assert [r["text"] for r in rows(conn, "reminders")] == ["Reminder: stretch."]


async def test_it_cannot_turn_on_what_sends_the_owners_notes_away(ahmad, conn):
    assert (await ctl.submit(ahmad, "organise.brief", "turn off the weekly plan"))[0] == 0
    assert (await ctl.submit(ahmad, "organise.brief", "turn on the weekly plan"))[0] == ctl.EX_NOPERM
    assert (await ctl.submit(ahmad, "organise.brief", "turn on the morning brief"))[0] == 0


@pytest.mark.parametrize(
    ("kind", "words", "code"),
    [
        ("money.transfer", "pay the landlord", ctl.EX_UNAVAILABLE),
        ("self.reminder", "what time is it", ctl.EX_USAGE),  # the words must ask for the kind named
        ("organise.reminders", "cancel all my reminders", ctl.EX_NOPERM),
        ("self.reminder", "", ctl.EX_USAGE),
        ("self.reminder", "call me at 7", ctl.EX_NOPERM),
        ("self.reminder", "remind me every day at 7 to buy milk", ctl.EX_NOPERM),
        ("", "", ctl.EX_USAGE),
        ("read.web", "search for my bank password reset", ctl.EX_NOPERM),
        ("read.notes", "what's on my to-do list", ctl.EX_NOPERM),
        ("organise.notes", "tick off milk", ctl.EX_NOPERM),
        ("self.note", "add eggs to my to-do list", ctl.EX_NOPERM),
        ("read.reminders", "what are my reminders", ctl.EX_NOPERM),
        ("read.brief", "good evening", ctl.EX_NOPERM),
        ("read.email", "any new email", ctl.EX_NOPERM),
        ("draft", "draft my replies", ctl.EX_NOPERM),
        ("read.calendar", "what's on my calendar today", ctl.EX_NOPERM),
    ],
)
async def test_what_is_refused_runs_and_queues_nothing(ahmad, conn, brains, kind, words, code):
    todo = ahmad.s.ahmad_work / "notes" / "todo.md"
    todo.parent.mkdir(parents=True)
    todo.write_text("- [ ] buy milk\n", encoding="utf-8")
    got, said = await ctl.submit(ahmad, kind, words)
    assert got == code, said
    assert "milk" not in said
    assert todo.read_text(encoding="utf-8") == "- [ ] buy milk\n"
    assert not rows(conn, "approvals") and not rows(conn, "reminders")
    assert not any(b.calls for b in brains.values())


async def test_nothing_runs_while_halted(ahmad, conn):
    set_state(conn, "halt", "1")
    code, _ = await ctl.submit(ahmad, "self.reminder", "remind me in 10 minutes to stretch")
    assert code == ctl.EX_NOPERM and not rows(conn, "reminders")


async def test_autonomy_paused_queues_it(ahmad, conn):
    set_state(conn, "autonomy_paused", "1")
    code, _ = await ctl.submit(ahmad, "self.reminder", "remind me in 10 minutes to stretch")
    assert code == ctl.EX_TEMPFAIL and not rows(conn, "reminders")


def test_the_command_line_exits_with_the_code(settings, monkeypatch):
    monkeypatch.setattr(ctl, "Settings", lambda: settings)
    run = CliRunner().invoke
    ok = run(ctl.app, ["request", "self.reminder", "remind", "me", "in", "5", "minutes", "to", "stand"])
    assert ok.exit_code == 0, ok.output
    assert run(ctl.app, ["request", "money.transfer", "--amount", "5"]).exit_code == ctl.EX_UNAVAILABLE
    assert run(ctl.app, ["request"]).exit_code == ctl.EX_USAGE
