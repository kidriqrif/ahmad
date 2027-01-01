"""Two-way calls, core side: the call state machine, what is said back, the audit rows and the fallback.
Every child here is a scripted fake that speaks the real protocol (callproto): no process, network or
sound."""

import asyncio
import contextlib
import json
import logging
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from ahmad import assistant as assistant_module
from ahmad import brains as brains_module
from ahmad.assistant import Assistant
from ahmad.computer import Result
from ahmad.core import callctl, calltext, ringer, store, studio
from ahmad.core import callproto as cp
from ahmad.policy import Action
from ahmad.skills import CAN_DO_AWAY
from tests.conftest import FakeBrain, until

START = [("ready", {"v": 1}), ("ringing", {}), ("connected", {})]
SILENCE = object()  # the owner says nothing: the child reports silence
DIE = object()  # the child's process ends without a word
MARKER = "zebra quartz marmalade"  # a transcript nobody could mistake for anything else


def ev(name: str, **fields) -> bytes:
    return cp.encode({"event": name, **fields})


class FakeChild:
    """Plays the child. It speaks the protocol: it answers every `say` and `speak` with `spoke`, then reacts
    to the owner script when the command listens, and answers a hang-up with `ended`. An owner item may be a
    function: it runs when Ahmad listens, and gives what is said. `mute` picks speak commands that are never
    heard through."""

    def __init__(self, owner=(), prelude=START, *, stubborn=False, on_send=None, on_wait=None, mute=None):
        self.q: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.owner = list(owner)
        self.stubborn = stubborn  # ignores a hang-up, like a stuck child
        self.on_send, self.on_wait, self.mute = on_send, on_wait, mute
        self.sent: list[dict] = []
        self.killed = 0
        self.gone = asyncio.Event()
        for item in prelude:
            self.q.put_nowait(item if isinstance(item, bytes) else ev(item[0], **item[1]))

    def leave(self) -> None:
        self.q.put_nowait(None)
        self.gone.set()

    def end(self, reason: str) -> None:
        self.q.put_nowait(ev("ended", reason=reason, seconds=0))
        self.leave()

    async def readline(self) -> bytes:
        return await self.q.get() or b""

    def send(self, line: bytes) -> None:
        cmd = cp.decode_command(line)
        self.sent.append(cmd)
        if self.on_send:
            self.on_send(cmd)
        if "hangup" in cmd:
            if not self.stubborn:
                self.end("hangup_by_core")
            return
        if "speak" in cmd and self.mute and self.mute(cmd["speak"]):
            return
        self.q.put_nowait(ev("spoke", key=cmd.get("say", cp.SPEECH_KEY)))
        if cmd["listen"] and self.owner:
            said = self.owner.pop(0)
            if callable(said):
                said = said()
            if said is SILENCE:
                self.q.put_nowait(ev("silence"))
            elif said is DIE:
                self.leave()
            else:
                self.q.put_nowait(ev("heard", text=said, seconds=1.0))

    def kill(self) -> None:
        self.killed += 1
        self.leave()

    async def wait(self) -> int:
        if self.on_wait:
            self.on_wait()
        await self.gone.wait()
        return 0

    def says(self) -> list[tuple[str, bool]]:
        """Everything said: the key of a fixed line, or the words of free text."""
        return [(c.get("say", c.get("speak")), c["listen"]) for c in self.sent if "hangup" not in c]

    def words(self) -> list[str]:
        return [c["speak"] for c in self.sent if "speak" in c]


def rows(conn, *decisions):
    q = conn.execute("SELECT decision, detail FROM audit WHERE kind='message.owner' ORDER BY id")
    out = [(r["decision"], json.loads(r["detail"]) if r["detail"] else {}) for r in q]
    return [r for r in out if not decisions or r[0] in decisions]


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    """Small limits, a fresh lock (one that was waited on belongs to its own test's event loop), no state
    left over from another test."""
    monkeypatch.setattr(ringer, "lock", asyncio.Lock())
    monkeypatch.setattr(callctl, "_failure", None)
    monkeypatch.setattr(callctl, "SPEAK_WAIT_SECONDS", 1)
    monkeypatch.setattr(cp, "READY_SECONDS", 0.3)
    monkeypatch.setattr(cp, "EXIT_GRACE_SECONDS", 0.3)


@pytest.fixture
def env(settings, conn, brains, monkeypatch):
    """A real assistant (so the real rules about a yes and a no apply), a recorded plain ring, held text."""
    s = settings.model_copy(update={"ahmad_calls": True})
    a = Assistant(s, conn, brains)
    sent = []

    async def handler(act):
        sent.append(act.target)
        return "sent"

    a.gate.register("message.contact", handler)
    e = SimpleNamespace(s=s, conn=conn, a=a, held=[], plain=[], handled=sent, lock_seen=[])

    async def ring_locked(_s, **_kw):
        e.lock_seen.append(("ring", ringer.lock.locked()))
        e.plain.append(1)

    monkeypatch.setattr(ringer, "configured", lambda _s: True)
    monkeypatch.setattr(ringer, "ring_locked", ring_locked)

    def place(child, *, urgent=True, approvals=(1,), **kw):
        async def spawn(_s):
            return child

        return callctl.place(
            s,
            conn,
            a,
            approvals=list(approvals),
            urgent=urgent,
            hold=e.held.append,
            spawn=kw.pop("spawn", spawn),
            why=kw.get("why"),
        )

    e.place = place
    return e


async def pending(a, target="Sam", urgent=True):
    out = await a.gate.run(
        Action("message.contact", target=target, summary=f"message {target}", urgent=urgent)
    )
    return out.approval


def decided(conn, n):
    return conn.execute("SELECT decided, decision FROM approvals WHERE id=?", (n,)).fetchone()


# --- a whole call ---------------------------------------------------------------------------------


def question(env, n) -> str:
    return env.a.gate.ask(n, call=True)


def everything(env) -> str:
    return json.dumps([tuple(r) for r in env.conn.execute("SELECT * FROM audit")])


def slow_hear(env, monkeypatch, release, *lines):
    """Make every turn wait for `release`, then give these lines, judged clear of private details."""

    async def hear(text, verified, trace=None, texted=False, call=False):
        env.asked = True
        await release.wait()
        trace["private"] = False
        for line in lines:
            yield line

    monkeypatch.setattr(env.a, "hear", hear)


async def test_two_way_dialogue_end_to_end(env):
    n = await pending(env.a)
    child = FakeChild(["tell me a joke please", "yes", SILENCE])
    out = await env.place(child, approvals=[n])
    q = question(env, n)
    assert child.says()[:2] == [("alert_urgent", False), (q, True)]
    answer, again = child.says()[2:4]
    assert answer[0].startswith("from ") and answer[1] is False  # a model's words are spoken
    assert again == (q, True)  # and the question is put once more
    assert child.says()[-2:] == [("sent", True), ("goodbye", False)]
    assert child.sent[-1] == {"hangup": True}
    assert (out.reason, out.exchanges, out.connected) == ("silence", 2, True)
    assert decided(env.conn, n)["decision"] == "approved" and env.handled == ["Sam"]
    assert env.held == [] and env.plain == [] and child.killed == 0  # all heard: nothing is held


async def test_a_calm_alert_opens_with_the_calm_line(env):
    child = FakeChild([SILENCE])
    await env.place(child, urgent=False)
    assert child.says()[:2] == [(calltext.opening_key(False), False), ("sorted", True)]


async def test_an_approval_answered_already_is_not_read_out(env):
    first, second = await pending(env.a, "A"), await pending(env.a, "B")
    await env.a.gate.approve(first)
    child = FakeChild([SILENCE])
    await env.place(child, approvals=[first, second])
    assert child.says()[1] == (question(env, second), True)


async def test_audit_rows_are_placed_answered_ended(env):
    n = await pending(env.a)
    out = await env.place(FakeChild(["what time is it", SILENCE]), approvals=[n])
    assert rows(env.conn) == [
        ("call placed", {"approvals": [n]}),
        ("call answered", {}),
        ("call ended", {"reason": "silence", "seconds": out.seconds, "exchanges": 1}),
    ]


async def test_nothing_said_by_either_side_reaches_the_audit_or_the_log(env, caplog):
    caplog.set_level(logging.DEBUG)
    env.a.brains["claude"] = env.a.brains["nim"] = env.a.brains["haiku"] = FakeBrain(f"{MARKER} answer")
    key = "nvapi-" + "fake-key-for-tests"
    child = FakeChild([f"tell me about {MARKER} {key}", f"{MARKER} again", SILENCE])
    out = await env.place(child)
    assert any("marmalade" in w for w in child.words())  # it was spoken
    await env.place(FakeChild(["x"], prelude=[("ready", {"v": 1}), b"junk " + MARKER.encode()]))
    for text in (everything(env), caplog.text, repr(out), " ".join(r.getMessage() for r in caplog.records)):
        assert "marmalade" not in text and key not in text


async def test_a_failing_turn_audits_only_the_error_class_and_keeps_the_question(env, monkeypatch):
    n = await pending(env.a)
    real = env.a.hear

    async def hear(text, verified, trace=None, texted=False, call=False):
        if MARKER in text:
            raise RuntimeError(f"boom {text}")
        async for line in real(text, verified, trace=trace, texted=texted, call=call):
            yield line

    monkeypatch.setattr(env.a, "hear", hear)
    child = FakeChild([MARKER, "yes", SILENCE])
    out = await env.place(child, approvals=[n])
    assert callctl.WENT_WRONG in child.words()  # and the call goes on
    assert out.reason == "silence" and env.handled == ["Sam"]  # and the yes still counts
    errors = env.conn.execute("SELECT detail FROM audit WHERE kind='core.error'").fetchall()
    assert [json.loads(r["detail"]) for r in errors] == [{"error": "RuntimeError"}]
    assert "marmalade" not in everything(env) and env.a.open is None


# --- yes and no -----------------------------------------------------------------------------------


async def test_yes_approves_only_the_question_just_read_then_the_next(env):
    first, second = await pending(env.a, "A"), await pending(env.a, "B")
    seen = []

    def yes():
        seen.append((decided(env.conn, first)["decision"], decided(env.conn, second)["decision"]))
        return "yes"

    child = FakeChild([yes, yes, "yes", SILENCE])
    await env.place(child, approvals=[first, second])
    assert seen == [(None, None), ("approved", None)]
    assert env.handled == ["A", "B"]  # each once: the third yes had no question to answer
    assert child.words()[1] == f"sent Next one. {question(env, second)}"


async def about_email(env):
    store.set_state(env.conn, "autonomy_paused", "1")  # so that it asks
    look = Action("read.email", target="inbox", summary="look at your new email")
    mail = (await env.a.gate.run(look)).approval
    store.set_state(env.conn, "autonomy_paused", "0")
    return mail


async def test_an_approval_about_email_is_asked_after_the_others(env):
    mail, first, second = await about_email(env), await pending(env.a, "A"), await pending(env.a, "B")
    child = FakeChild(["yes", "yes", "yes", SILENCE])
    await env.place(child, approvals=[mail, first, second])
    assert child.words() == [
        question(env, first),
        f"sent Next one. {question(env, second)}",
        f"sent Next one. {question(env, mail)}",
        callctl.FIXED[assistant_module.YES_UNVERIFIED],
    ]
    assert env.handled == ["A", "B"] and env.a.gate.waiting() == [mail]


async def test_on_a_call_about_email_the_others_can_be_answered(env):
    mail, other = await about_email(env), await pending(env.a, "A")
    talk = ["tell me a joke", "what's waiting", "tell me a joke", "tell me a joke"]
    child = FakeChild([*talk, "yes", "yes", SILENCE])
    await env.place(child, approvals=[mail])
    assert child.words()[0] == question(env, mail)
    assert f"2 things are waiting. First one. {question(env, other)}" in child.words()
    # both were put twice by then, so the first yes only has a question read again: not the one about email
    assert child.words()[-2:] == [question(env, other), f"sent Next one. {question(env, mail)}"]
    assert env.handled == ["A"] and env.a.gate.waiting() == [mail]


async def test_a_no_rejects_an_approval_about_email_also_after_a_refused_yes(env):
    mail = await about_email(env)
    child = FakeChild(["remind me in 10 minutes to eat", "yes", "cancel that", SILENCE])
    await env.place(child, approvals=[mail])
    assert decided(env.conn, mail)["decision"] == "rejected"
    assert env.conn.execute("SELECT cancelled FROM reminders").fetchone()["cancelled"] is None


@pytest.mark.parametrize("word", ["okay", "sure"])
async def test_okay_in_conversation_approves_nothing(env, word):
    n = await pending(env.a)
    child = FakeChild(["tell me a joke", "what is a good joke", word, SILENCE])
    await env.place(child, approvals=[n])
    assert child.words().count(question(env, n)) == 3  # put again once, and once more for the bare "okay"
    assert decided(env.conn, n)["decided"] is None and env.handled == []


@pytest.mark.parametrize(
    ("reply", "decision"), [("yes", "approved"), ("yes go ahead", "approved"), ("cancel that", "rejected")]
)
async def test_a_clear_answer_after_misheard_ones_puts_the_question_again(env, reply, decision):
    n = await pending(env.a)
    said = ["remind me in 10 minutes to eat", "yes go a head", "ya", reply, reply, SILENCE]
    await env.place(FakeChild(said), approvals=[n])
    assert decided(env.conn, n)["decision"] == decision
    assert env.conn.execute("SELECT cancelled FROM reminders").fetchone()["cancelled"] is None


async def test_a_yes_to_his_own_question_is_answered_before_the_approval_is_read_again(env, monkeypatch):
    n = await pending(env.a)
    heard = []

    async def think(_chain, messages, **_kw):
        heard.append(messages[-1]["content"])
        return "Cats purr. Want more?", "nim"

    monkeypatch.setattr(env.a, "think", think)
    child = FakeChild(["tell me about cats", "and about dogs", "yes", SILENCE])
    await env.place(child, approvals=[n])
    assert heard == ["tell me about cats", "and about dogs", "yes"]
    assert child.words()[-1] == question(env, n) and decided(env.conn, n)["decided"] is None


async def test_a_late_yes_reads_out_no_question_that_is_gone_or_was_never_put(env):
    n = await pending(env.a)

    def yes():
        env.conn.execute("UPDATE approvals SET expires=? WHERE id=?", ("2000-01-01", n))
        return "yes"

    child = FakeChild(["tell me a joke", "another one", yes, SILENCE])
    await env.place(child, approvals=[n])
    assert child.words().count(question(env, n)) == 2
    other = await pending(env.a, "B")
    child = FakeChild(["yes", SILENCE])
    await env.place(child, approvals=[])
    assert question(env, other) not in child.words() and env.handled == []


async def test_a_yes_lands_on_the_question_read_out_whatever_the_laptop_has_open(env):
    first, second = await pending(env.a, "A"), await pending(env.a, "B")

    def yes():
        env.a.open = ("approval", second)  # the laptop asks about another one in the middle of the call
        return "yes"

    await env.place(FakeChild([yes, SILENCE]), approvals=[first])
    assert env.handled == ["A"] and decided(env.conn, second)["decided"] is None


async def test_a_question_put_on_a_call_is_not_left_open_for_the_laptop(env):
    await pending(env.a, "A")
    second = await pending(env.a, "B")
    await env.place(FakeChild(["yes", SILENCE]), approvals=[1])  # reads out B after A, then hangs up
    assert env.a.open is None and decided(env.conn, second)["decided"] is None


async def test_a_yes_does_nothing_once_the_question_was_answered_elsewhere(env):
    n = await pending(env.a)

    def yes():
        env.conn.execute("UPDATE approvals SET expires=? WHERE id=?", ("2000-01-01", n))
        return "yes"

    child = FakeChild([yes, SILENCE])
    await env.place(child, approvals=[n])
    assert env.handled == [] and "gone already" in child.words()[1]


async def test_spoken_no_rejects_the_one_read_out(env):
    first, second = await pending(env.a, "A"), await pending(env.a, "B")
    child = FakeChild(["no", SILENCE])
    await env.place(child, approvals=[first, second])
    assert decided(env.conn, first)["decision"] == "rejected"
    assert decided(env.conn, second)["decided"] is None and env.handled == []
    assert question(env, second) in child.words()[1]


@pytest.mark.parametrize(
    ("said", "line"),
    [("...", "didnt_catch"), ("stop everything", "no_stop"), ("I'm asking because", "didnt_catch")],
)
async def test_a_fixed_reply_leaves_the_question_open_and_never_reaches_hear(env, said, line):
    n = await pending(env.a)
    if said == "I'm asking because":
        said = " ".join(question(env, n).split(". ")[1].split()[:5])  # its own words played back
    child = FakeChild([said, "yes", SILENCE])
    await env.place(child, approvals=[n])
    assert child.says()[2] == (line, True)
    assert env.handled == ["Sam"] and not store.is_halted(env.conn)


@pytest.mark.parametrize("said", ["Still working on it", "I only take that one at the laptop or by text."])
async def test_our_own_line_played_back_is_an_echo(env, said):
    child = FakeChild([said, SILENCE])
    await env.place(child)
    assert child.says()[2] == ("didnt_catch", True) and child.words() == []


@pytest.mark.parametrize(
    ("said", "echo"),
    [("go ahead", True), ("and tell me the", True), ("tell me", False), ("yeah", False)],
)
async def test_a_piece_of_what_was_just_said_is_an_echo_only_if_long_or_a_reply(env, said, echo):
    out = await env.a.gate.run(Action("message.contact", target="Sam", summary="go ahead and tell me the"))
    child = FakeChild([said, SILENCE])
    await env.place(child, approvals=[out.approval])
    assert (child.says()[2] == ("didnt_catch", True)) is echo


async def test_okay_answers_the_second_question_although_the_answer_before_it_said_okay(env):
    first, second = await pending(env.a), await pending(env.a, "Sam")
    child = FakeChild(["no", "okay", SILENCE])
    await env.place(child, approvals=[first, second])
    assert child.words()[1].startswith("Okay, I won't. Next one.")
    assert decided(env.conn, first)["decision"] == "rejected"
    assert decided(env.conn, second)["decision"] == "approved" and env.handled == ["Sam"]


async def test_leave_it_refuses_although_the_question_says_those_words(env):
    n = await pending(env.a)
    await env.place(FakeChild(["leave it", SILENCE]), approvals=[n])
    assert decided(env.conn, n)["decision"] == "rejected" and env.handled == []


@pytest.mark.parametrize("said", ["bye", "Goodbye.", "That's all.", "nothing else", "talk to you later"])
async def test_bye_hangs_up(env, said):
    child = FakeChild([said])
    out = await env.place(child)
    assert child.says()[-1] == ("goodbye", False) and child.sent[-1] == {"hangup": True}
    assert out.reason == "said_bye"


@pytest.mark.parametrize("said", ["carry on", "you can do things on your own"])
async def test_loosening_is_still_refused_on_a_call_in_call_words(env, said):
    child = FakeChild([said, SILENCE])
    await env.place(child)
    assert child.words() == ["That only works at the laptop, so I've left things as they are."]


async def test_there_is_no_cap_on_the_number_of_turns(env):
    child = FakeChild([f"tell me joke number {i}" for i in range(6)] + [SILENCE])
    out = await env.place(child)
    assert (out.reason, out.exchanges) == ("silence", 6) and len(child.words()) == 6


# --- private answers are said too (owner, 2026-12-23) ----------------------------------------------


@pytest.mark.parametrize("trace_says", [{"private": True}, {}, {"private": True, "done": True}])
async def test_a_private_answer_is_said_on_the_call_and_not_at_the_laptop(env, monkeypatch, trace_says):
    async def hear(text, verified, trace=None, texted=False, call=False):
        trace.update(trace_says)
        yield MARKER

    monkeypatch.setattr(env.a, "hear", hear)
    child = FakeChild(["what is on my screen", SILENCE])
    await env.place(child)
    assert child.words() == [MARKER] and env.held == []


async def test_an_answer_that_comes_after_the_call_is_held_once(env, monkeypatch):
    release = asyncio.Event()

    async def hear(text, verified, trace=None, texted=False, call=False):
        env.asked = True
        await release.wait()
        yield MARKER

    monkeypatch.setattr(env.a, "hear", hear)
    child = FakeChild(["what did it say"])
    task = asyncio.ensure_future(env.place(child))
    await until(lambda: hasattr(env, "asked"))
    child.end("owner_hung_up")
    await asyncio.wait_for(task, 5)
    release.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert env.held == [f"Answer to your call: {MARKER}"]


async def test_the_result_of_a_yes_is_said_and_then_the_next_question(env):
    async def handler(act):
        return "The bank says hello."

    env.a.gate.handlers["message.contact"] = handler
    first, second = await pending(env.a, "A"), await pending(env.a, "B")
    child = FakeChild(["yes", SILENCE])
    await env.place(child, approvals=[first, second])
    assert child.words()[1].startswith("The bank says hello.")
    assert child.words()[1].endswith(question(env, second)) and env.held == []


async def test_asked_what_he_can_do_on_a_call_he_says_what_is_true_there(env):
    child = FakeChild(["what are you capable of", SILENCE])
    await env.place(child)
    assert child.words() == [CAN_DO_AWAY] == [env.a.history[-1]["content"]]  # and remembers what he said
    assert "key" not in CAN_DO_AWAY and "email" not in CAN_DO_AWAY


async def test_words_dropped_as_an_echo_get_through_when_said_again(env, monkeypatch):
    async def hear(text, verified, trace=None, texted=False, call=False):
        yield "Yes, just say turn the volume down." if "can you" in text else "Done."

    monkeypatch.setattr(env.a, "hear", hear)
    child = FakeChild(["can you do sound", "turn the volume down", "turn the volume down", SILENCE])
    await env.place(child)
    assert child.words() == ["Yes, just say turn the volume down.", "Done."]


async def test_a_call_cannot_draw_out_an_earlier_private_turn(env, monkeypatch):
    env.a._remember(env.a.epoch, "my bank code", MARKER, True)
    seen = []

    async def think(chain, messages, **_kw):
        seen.extend(messages)
        return "Nothing much.", "nim"

    monkeypatch.setattr(env.a, "think", think)
    child = FakeChild(["how was the day", SILENCE])
    await env.place(child)
    assert MARKER not in str(seen) and child.words() == ["Nothing much."] and env.held == []


async def test_a_call_sees_its_own_private_turns_and_nothing_else_does(env, monkeypatch):
    seen = []

    async def think(chain, messages, **_kw):
        seen.append(str(messages))
        return "Nothing much.", "nim"

    monkeypatch.setattr(env.a, "think", think)

    def at_the_laptop():  # while the call is on
        env.a._remember(env.a.epoch, "read it", "LAPTOP-ONLY", True)
        return "and the second one"

    await env.place(FakeChild([f"my password is {MARKER}", at_the_laptop, SILENCE]))
    assert MARKER in seen[1] and "LAPTOP-ONLY" not in seen[1]
    assert env.a.history[-1]["private"]  # it saw a private turn, so it may repeat it

    await env.place(FakeChild(["how was the day", SILENCE]))
    for how in ({"texted": True}, {"call": True}):  # a text, and a call turn with no mark
        [line async for line in env.a.hear("how was the day", False, **how)]
    assert len(seen) == 5 and not any(MARKER in s or "LAPTOP-ONLY" in s for s in seen[2:])


async def test_a_follow_up_on_a_call_reaches_the_planner_with_the_last_answer(env, monkeypatch):
    pasts = []

    async def direct(request):
        return None

    async def plan(request, override, past):
        pasts.append(str(past))
        return Result(f"{MARKER} 5551234567", True, True)

    monkeypatch.setattr(env.a.computer, "direct", direct)
    monkeypatch.setattr(env.a.computer, "plan", plan)
    await env.place(FakeChild(["open notepad", "open the calculator", SILENCE]))
    assert MARKER not in pasts[0] and MARKER in pasts[1]
    assert "5551234567" not in pasts[1]  # left out when it was said, so a follow-up cannot bring it back


# --- long answers, long tasks, and a call that ends first -----------------------------------------


def test_pieces_are_whole_sentences_within_the_limit_and_nothing_unsayable():
    long = " ".join(f"Sentence number {i} is here." for i in range(100)) + " " + "x" * 2000
    got = callctl.pieces(long)
    assert len(got) > 3 and all(0 < len(p) <= cp.MAX_SPEAK_CHARS for p in got)
    assert "".join(got).replace(" ", "") == long.replace(" ", "")
    for p in got:
        cp.encode({"speak": p, "listen": False})
    assert callctl.pieces("a\x00b\n\t c. ...  !!") == ["a b c."]
    assert callctl.pieces(" \x01 ... ") == []


async def test_a_long_answer_goes_in_parts_and_only_the_last_listens(env, monkeypatch):
    release = asyncio.Event()
    release.set()
    words = "This is one sentence of the answer. " * 80
    slow_hear(env, monkeypatch, release, words)
    child = FakeChild(["tell me a story", SILENCE])
    await env.place(child)
    parts = [c for c in child.sent if "speak" in c]
    assert [c["listen"] for c in parts] == [False] * (len(parts) - 1) + [True] and len(parts) > 2
    assert " ".join(c["speak"] for c in parts) == words.strip() and env.held == []


async def test_an_answer_with_nothing_to_say_is_didnt_catch(env, monkeypatch):
    release = asyncio.Event()
    release.set()
    slow_hear(env, monkeypatch, release, "...")
    child = FakeChild(["tell me a joke", SILENCE])
    await env.place(child)
    assert child.says()[2] == ("didnt_catch", True) and env.held == []


async def test_a_slow_task_says_it_is_still_going(env, monkeypatch):
    monkeypatch.setattr(callctl, "STILL_SECONDS", 0.05)
    release = asyncio.Event()

    async def hear(text, verified, trace=None, texted=False, call=False):
        await release.wait()
        trace["private"] = False
        yield "Opened it."

    monkeypatch.setattr(env.a, "hear", hear)
    child = FakeChild(["open notepad", SILENCE])
    child.on_send = lambda cmd: release.set() if child.says().count(("still_on_it", False)) >= 2 else None
    await env.place(child)
    assert child.says()[2] == ("still_on_it", False)
    assert child.words() == ["Opened it."] and env.held == []


@pytest.mark.parametrize("ending", ["owner_hung_up", "max_time", "hard_limit"])
async def test_a_task_that_outlives_the_call_finishes_once_and_is_held_once(env, monkeypatch, ending):
    release, runs = asyncio.Event(), []

    async def hear(text, verified, trace=None, texted=False, call=False):
        env.asked = True
        await release.wait()
        runs.append(text)
        yield "Opened it."

    monkeypatch.setattr(env.a, "hear", hear)
    child = FakeChild(["open notepad"])
    if ending == "max_time":
        monkeypatch.setattr(cp, "MAX_CALL_SECONDS", 1.3)  # the soft limit: 0.3 with SPEAK_WAIT_SECONDS 1
    if ending == "hard_limit":
        monkeypatch.setattr(cp, "HARD_LIMIT_SECONDS", 0.3)
    task = asyncio.ensure_future(env.place(child))
    env.a.track(task)
    if ending == "owner_hung_up":
        await until(lambda: hasattr(env, "asked"))
        child.end(ending)
    out = await asyncio.wait_for(task, 5)
    assert out.reason == ending and not ringer.lock.locked() and env.held == []
    if ending == "max_time":
        assert child.says()[-2:] == [("result_later", False), ("goodbye", False)]
    release.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert runs == ["open notepad"] and env.held == ["Answer to your call: Opened it."]
    assert not env.a.tasks


async def test_an_unheard_answer_from_the_owners_notes_is_not_said_at_the_laptop(env, monkeypatch):
    async def hear(text, verified, trace=None, texted=False, call=False):
        trace |= {"private": True, "owner_only": True}
        yield MARKER

    monkeypatch.setattr(env.a, "hear", hear)
    child = FakeChild(["what do i pay"], mute=lambda _text: True)
    child.on_send = lambda cmd: child.end("owner_hung_up") if "speak" in cmd else None
    await env.place(child)
    assert child.words() == [MARKER] and env.held == [callctl.UNHEARD]


async def test_a_trusted_phone_is_texted_the_answer_it_did_not_hear(env, monkeypatch, trusted_phone):
    async def hear(text, verified, trace=None, texted=False, call=False):
        trace |= {"private": True, "owner_only": True, "piece": "A post."}
        yield MARKER

    monkeypatch.setattr(env.a, "hear", hear)
    monkeypatch.setattr(callctl.notify, "configured", lambda _s: True)
    child = FakeChild(["what do i pay"], mute=lambda _text: True)
    child.on_send = lambda cmd: child.end("owner_hung_up") if "speak" in cmd else None
    await env.place(child)
    assert env.held == ["A post.", f"Answer to your call: {MARKER}"]
    assert all(isinstance(x, callctl.notify.PhoneOnly) for x in env.held)


@pytest.mark.parametrize("arrives", [True, False, None])
async def test_a_piece_too_long_for_one_message_goes_as_a_file(env, monkeypatch, arrives):
    piece, files = "# Lease\n" + "word " * 1000, []

    async def hear(text, verified, trace, **kw):
        trace |= {"private": True, "owner_only": True, "piece": piece}
        yield "It's written."

    async def text_piece(p):
        files.append(p)
        if arrives is None:  # a halt meanwhile
            raise asyncio.CancelledError
        return arrives

    monkeypatch.setattr(env.a, "hear", hear)
    monkeypatch.setattr(env.a, "text_piece", text_piece)
    await env.place(FakeChild(["read my contract", SILENCE]), approvals=[])
    await until(lambda: files and not env.a.tasks)
    held = [h for h in env.held if isinstance(h, callctl.notify.PhoneOnly)]
    assert files == [piece] and held == ([] if arrives else [piece])


@pytest.mark.parametrize(("said", "level"), [("yes", 2), ("no", None)])
async def test_a_trusted_call_offers_to_stop_asking(env, monkeypatch, trusted_phone, said, level):
    saved = []
    monkeypatch.setattr(env.a.gate, "offer_due", lambda _kind: True)
    monkeypatch.setattr(env.a, "_save", lambda *a: saved.append(a) or "Okay, saved.")
    n = await pending(env.a)
    child = FakeChild(["yes", said, SILENCE])
    await env.place(child, approvals=[n])
    offer = next(w for w in child.words() if "Want me to stop asking?" in w)
    assert "yes" not in offer.lower() and env.handled == ["Sam"]
    assert bool(saved) is (level is not None) and env.a.open is None


async def test_an_answer_cut_off_by_a_hang_up_is_held(env):
    child = FakeChild(["tell me a joke"], mute=lambda _text: True)
    child.on_send = lambda cmd: child.end("owner_hung_up") if "speak" in cmd else None
    await env.place(child)
    (held,) = env.held
    assert held == f"Answer to your call: {child.words()[0]}"


async def test_at_the_time_limit_a_text_still_playing_is_cut_and_held(env, monkeypatch):
    monkeypatch.setattr(cp, "MAX_CALL_SECONDS", 1.3)
    child = FakeChild(["tell me a joke"], mute=lambda _text: True)
    out = await env.place(child)
    assert out.reason == "max_time" and len(env.held) == 1
    assert child.says()[-1][0] == child.words()[-1]  # no goodbye behind it
    assert child.sent[-1] == {"hangup": True}


async def test_a_question_cut_off_is_not_held(env):
    n = await pending(env.a)
    child = FakeChild([], mute=lambda _text: True)
    child.on_send = lambda cmd: child.end("owner_hung_up") if "speak" in cmd else None
    await env.place(child, approvals=[n])
    assert env.held == [] and decided(env.conn, n)["decided"] is None


async def test_max_call_time_says_goodbye_and_hangs_up(env, monkeypatch):
    monkeypatch.setattr(cp, "MAX_CALL_SECONDS", 1.2)
    child = FakeChild([])  # the owner never says anything and the child never reports silence
    out = await env.place(child)
    assert child.says() == [("alert_urgent", False), ("sorted", True), ("goodbye", False)]
    assert out.reason == "max_time" and child.sent[-1] == {"hangup": True}


def test_core_closes_before_the_child_would_cut_it_off():
    assert callctl.soft_limit() < cp.MAX_CALL_SECONDS


async def test_a_halt_during_a_task_cancels_it_and_holds_nothing(env, monkeypatch):
    release = asyncio.Event()
    slow_hear(env, monkeypatch, release, "Opened it.")
    child = FakeChild(["open notepad"])
    task = asyncio.ensure_future(env.place(child))
    env.a.track(task)
    await until(lambda: hasattr(env, "asked"))
    env.a.halt()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    await asyncio.sleep(0.01)
    assert child.killed == 1 and env.held == [] and not env.a.tasks


async def test_a_halt_raised_by_the_task_ends_the_call_and_the_task_still_finishes(env, monkeypatch):
    async def hear(text, verified, trace=None, texted=False, call=False):
        env.a.halt()  # as computer.py does when the owner takes the mouse
        await asyncio.sleep(0.05)
        yield "Stopped there."

    monkeypatch.setattr(env.a, "hear", hear)
    task = asyncio.ensure_future(env.place(FakeChild(["open notepad"])))
    env.a.track(task)
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.1)
    assert env.held == ["Answer to your call: Stopped there."]


# --- the end of a call: halts, limits, a dead child -----------------------------------------------


async def test_halt_from_another_task_cancels_the_call_and_audits_halted(env):
    child = FakeChild([])  # connected, and then nothing is said
    task = asyncio.ensure_future(env.place(child))
    env.a.track(task)
    await until(lambda: len(child.says()) == 2)
    env.a.halt()  # the owner says stop at the laptop
    with pytest.raises(asyncio.CancelledError):
        await task
    assert child.killed == 1 and len(child.says()) == 2  # killed, and Ahmad said nothing more
    assert [r[1]["reason"] for r in rows(env.conn, "call ended")] == ["halted"]
    assert env.plain == []  # a halt never means a ring


async def test_cancelled_call_still_audits_call_ended(env):
    child = FakeChild([], prelude=[("ready", {"v": 1})])  # cancelled before the phone rings
    task = asyncio.ensure_future(env.place(child))
    await until(child.q.empty)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert child.killed == 1 and env.plain == []
    assert rows(env.conn) == [("call ended", {"reason": "halted", "seconds": 0, "exchanges": 0})]


async def test_halt_cancels_and_kills_the_child(env):
    child = FakeChild([], stubborn=True)
    task = asyncio.ensure_future(env.place(child))
    env.a.track(task)
    await until(lambda: len(child.says()) == 2)
    env.a.halt()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert child.killed >= 1 and child.gone.is_set() and not ringer.lock.locked()


async def test_a_second_halt_cannot_skip_the_cleanup(env):
    child = FakeChild([])
    task = asyncio.ensure_future(env.place(child))
    await until(lambda: len(child.says()) == 2)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert child.gone.is_set() and not ringer.lock.locked()
    assert len(rows(env.conn, "call ended")) == 1


async def test_a_full_disk_at_the_end_of_a_call_still_leaves_no_child(env, monkeypatch):
    real = callctl.audit

    def full(conn, actor, event, decision, *args, **kwargs):
        if decision == "call ended":
            raise sqlite3.OperationalError("database or disk is full")
        return real(conn, actor, event, decision, *args, **kwargs)

    monkeypatch.setattr(callctl, "audit", full)
    child = FakeChild([])
    task = asyncio.ensure_future(env.place(child))
    await until(lambda: len(child.says()) == 2)
    task.cancel()
    with pytest.raises(sqlite3.OperationalError):
        await task
    assert child.killed == 1 and child.gone.is_set() and not ringer.lock.locked()


async def test_hard_limit_kills_and_records_hard_limit(env, monkeypatch):
    monkeypatch.setattr(cp, "HARD_LIMIT_SECONDS", 0.3)
    child = FakeChild([])
    out = await asyncio.wait_for(env.place(child), 5)
    assert out.reason == "hard_limit" and child.killed == 1 and not ringer.lock.locked()
    assert rows(env.conn, "call ended")[0][1]["reason"] == "hard_limit"
    assert env.plain == []  # the phone rang: no second ring


async def test_a_hard_limit_before_ringing_is_not_reported_as_a_ring(env, monkeypatch):
    monkeypatch.setattr(cp, "HARD_LIMIT_SECONDS", 0.1)
    monkeypatch.setattr(cp, "READY_SECONDS", 30)
    with pytest.raises(ringer.RingFailed, match="the call did not start"):
        await asyncio.wait_for(env.place(FakeChild([], prelude=[("ready", {"v": 1})])), 5)
    assert env.plain == []  # hard_limit is not a fallback reason


async def test_protocol_error_hangs_up_then_kills(env):
    child = FakeChild([], prelude=[("ready", {"v": 1}), b"this is not json\n"], stubborn=True)
    await env.place(child)
    assert child.sent == [{"hangup": True}]  # asked to leave first
    assert child.killed == 1  # and killed when it did not
    assert rows(env.conn, "call ended")[0][1]["reason"] == "protocol_error"
    assert env.plain == [1]  # before ringing, protocol_error falls back


async def test_a_line_that_is_too_long_is_a_protocol_error(env):
    class Wide(FakeChild):
        async def readline(self):
            if not self.q.empty():
                return await super().readline()
            raise ValueError("Separator is not found, and chunk exceed the limit")

    child = Wide([], prelude=[("ready", {"v": 1}), ("ringing", {}), ("connected", {})])
    out = await env.place(child)
    assert out.reason == "protocol_error" and env.plain == []  # it rang already


async def test_a_ring_seen_while_hanging_up_still_forbids_the_plain_ring(env):
    child = FakeChild([], prelude=[("ready", {"v": 1}), b"not json\n", ("ringing", {})])
    out = await env.place(child)
    assert out.reason == "protocol_error" and env.plain == []
    assert [r[0] for r in rows(env.conn)] == ["call placed", "call ended"]  # the ring is on the record


@pytest.mark.parametrize("event", [("refused", {"what": "say"}), ("ready", {"v": 1}), ("ringing", {})])
async def test_an_event_out_of_place_after_connected_is_a_protocol_error(env, event):
    out = await env.place(FakeChild([], prelude=[*START, event]))
    assert out.reason in {"protocol_error"} and env.plain == []


async def test_the_owner_hanging_up_is_recorded(env):
    child = FakeChild([])
    child.on_send = lambda cmd: child.end("owner_hung_up") if cmd.get("listen") else None
    out = await env.place(child)
    assert out.reason == "owner_hung_up" and out.connected and env.plain == []
    assert child.says() == [("alert_urgent", False), ("sorted", True)]  # no hang-up to a child that has gone


# --- fallback to the plain ring -------------------------------------------------------------------


async def test_child_that_cannot_start_falls_back_to_plain_ring(env):
    async def spawn(_s):
        raise OSError("the program could not be started: C:\\secret path")

    out = await env.place(None, spawn=spawn)
    assert out.reason == "child_start_failed" and env.plain == [1]
    assert rows(env.conn) == [("call ended", {"reason": "child_start_failed", "seconds": 0, "exchanges": 0})]
    assert "secret path" not in json.dumps([tuple(r) for r in env.conn.execute("SELECT * FROM audit")])


async def test_a_child_that_is_never_ready_is_killed_and_falls_back(env):
    child = FakeChild([], prelude=[])
    out = await env.place(child)
    assert out.reason == "ready_timeout" and child.killed == 1 and env.plain == [1]


async def test_child_dead_before_ringing_falls_back_to_plain_ring_once(env):
    child = FakeChild([], prelude=[("ready", {"v": 1})])
    child.leave()
    out = await env.place(child)
    assert out.reason == "child_died_early" and env.plain == [1]


async def test_no_plain_ring_after_ringing(env):
    child = FakeChild([DIE])
    out = await env.place(child)
    assert out.reason == "child_died" and out.connected and env.plain == []
    assert [r[0] for r in rows(env.conn)] == ["call placed", "call answered", "call ended"]


@pytest.mark.parametrize("late", ["ringing", "connected", "spoke", "heard", "silence"])
async def test_any_sign_of_a_ring_forbids_the_plain_ring(env, late):
    """Even events out of order count: a child that sent one of these may have rung the phone."""
    fields = {"spoke": {"key": "goodbye"}, "heard": {"text": "hi", "seconds": 1}}.get(late, {})
    child = FakeChild([], prelude=[("ready", {"v": 1}), (late, fields)])
    child.leave()
    await env.place(child)
    assert env.plain == []


@pytest.mark.parametrize("reason", sorted(cp.CHILD_REASONS))
@pytest.mark.parametrize("rang", [False, True])
async def test_a_child_that_ends_itself_follows_the_rule(env, reason, rang):
    prelude = [("ready", {"v": 1}), *([("ringing", {})] if rang else [])]
    child = FakeChild([], prelude=prelude)
    child.end(reason)
    if reason == "ring_failed" or (not rang and reason not in cp.FALLBACK_REASONS):
        with pytest.raises(ringer.RingFailed):
            await env.place(child)
    else:
        out = await env.place(child)
        assert out.reason == reason
    assert env.plain == ([1] if not rang and reason in cp.FALLBACK_REASONS else [])
    assert rows(env.conn, "call ended")[0][1]["reason"] == reason


@pytest.mark.parametrize("reason", sorted(cp.CHILD_REASONS | cp.CORE_REASONS))
@pytest.mark.parametrize("rang", [False, True])
async def test_fallback_runs_only_for_the_listed_reasons_and_only_before_ringing(
    env, monkeypatch, reason, rang
):
    async def run(self, spawn_child):
        self.rang = rang
        return callctl.Outcome(reason, 0, 0, rang)

    monkeypatch.setattr(callctl._Call, "run", run)
    expected = (not rang) and reason in cp.FALLBACK_REASONS
    if reason == "ring_failed" or (not rang and not expected):
        with pytest.raises(ringer.RingFailed):
            await env.place(FakeChild())
    else:
        assert (await env.place(FakeChild())).reason == reason
    assert env.plain == ([1] if expected else [])
    assert not ringer.lock.locked()


@pytest.mark.parametrize(
    ("reason", "message"),
    [
        ("not_signed_in", "the ringer is not signed in"),
        ("not_configured", "the ringer is not set up"),
        ("ring_failed", "the call was refused"),
    ],
)
async def test_not_signed_in_raises_ring_failed_and_does_not_fall_back(env, reason, message):
    child = FakeChild([], prelude=[("ready", {"v": 1})])
    child.end(reason)
    with pytest.raises(ringer.RingFailed) as e:
        await env.place(child)
    assert str(e.value) == message and env.plain == []
    assert rows(env.conn, "call ended")[0][1]["reason"] == reason


async def test_a_call_telegram_refuses_after_ringing_was_announced_is_a_failed_ring(env):
    child = FakeChild([], prelude=[("ready", {"v": 1}), ("ringing", {})])  # as the real child does it
    child.end("ring_failed")
    with pytest.raises(ringer.RingFailed, match="refused"):
        await env.place(child)
    assert env.plain == []


@pytest.mark.parametrize("reason", ["declined", "busy", "no_answer", "media_failed"])
async def test_declined_busy_no_answer_do_not_ring_again(env, reason):
    child = FakeChild([], prelude=[("ready", {"v": 1}), ("ringing", {})])
    child.end(reason)
    out = await env.place(child)
    assert out.reason == reason and not out.connected and env.plain == []
    assert [r[0] for r in rows(env.conn)] == ["call placed", "call ended"]


async def test_the_plain_ring_failing_is_the_callers_to_audit(env, monkeypatch):
    async def broken(_s, **_kw):
        raise ringer.RingFailed("the ringer is not signed in")

    monkeypatch.setattr(ringer, "ring_locked", broken)
    with pytest.raises(ringer.RingFailed):
        await env.place(FakeChild([], prelude=[]))
    assert len(rows(env.conn, "call ended")) == 1 and not ringer.lock.locked()


async def test_a_ringer_that_is_not_set_up_never_waits_or_starts_a_child(env, monkeypatch):
    monkeypatch.setattr(ringer, "configured", lambda _s: False)
    started = []

    async def spawn(_s):
        started.append(1)

    async with ringer.lock:  # a call is running: this one must not even queue
        with pytest.raises(ringer.RingFailed, match="not set up"):
            await asyncio.wait_for(env.place(None, spawn=spawn), 1)
    assert started == [] and rows(env.conn) == []


# --- one holder of the ringer session -------------------------------------------------------------


async def test_ringer_lock_is_held_for_the_whole_call_and_the_fallback(env):
    seen = []
    child = FakeChild(
        ["tell me a joke", SILENCE],
        on_send=lambda _c: seen.append(("send", ringer.lock.locked())),
        on_wait=lambda: seen.append(("wait", ringer.lock.locked())),
    )
    await env.place(child)
    assert seen and all(held for _, held in seen) and ("wait", True) in seen
    assert not ringer.lock.locked()

    await env.place(FakeChild([], prelude=[]))  # no ready: killed, then the plain ring
    assert env.lock_seen == [("ring", True)]  # inside the same lock, after the child was awaited
    assert not ringer.lock.locked()


async def test_the_plain_ring_waits_until_the_child_has_exited(env, monkeypatch):
    order = []
    child = FakeChild([], prelude=[], on_wait=lambda: order.append("child awaited"))

    async def ring_locked(_s, **_kw):
        order.append("plain ring")

    monkeypatch.setattr(ringer, "ring_locked", ring_locked)
    await env.place(child)
    assert order == ["child awaited", "plain ring"]


async def test_second_call_waits_for_the_first(env):
    first = FakeChild([])
    second = FakeChild([], prelude=[])
    second.end("not_signed_in")
    spawned = []

    def spawner(child):
        async def spawn(_s):
            spawned.append(child)
            return child

        return spawn

    one = asyncio.ensure_future(env.place(None, spawn=spawner(first)))
    await until(lambda: spawned)
    two = asyncio.ensure_future(env.place(None, spawn=spawner(second)))
    await asyncio.sleep(0.1)
    assert spawned == [first]  # the second call has not touched the ringer
    first.end("owner_hung_up")
    assert (await asyncio.wait_for(one, 2)).reason == "owner_hung_up"
    with pytest.raises(ringer.RingFailed):
        await asyncio.wait_for(two, 2)
    assert spawned == [first, second]


# --- is it on, and can it work --------------------------------------------------------------------


def test_enabled_needs_the_switch_and_a_configured_ringer(settings, monkeypatch):
    on = settings.model_copy(update={"ahmad_calls": True})
    monkeypatch.setattr(ringer, "configured", lambda _s: True)
    assert callctl.enabled(on) and not callctl.enabled(settings)
    monkeypatch.setattr(ringer, "configured", lambda _s: False)
    assert not callctl.enabled(on)


def test_unavailable_reason_names_the_first_thing_that_is_missing(settings, monkeypatch):
    monkeypatch.setattr(ringer, "configured", lambda _s: True)
    on = settings.model_copy(update={"ahmad_calls": True})
    models = SimpleNamespace(ready=lambda _s: False)
    monkeypatch.setattr(callctl, "_models", lambda: models)
    monkeypatch.setattr(callctl, "EXTRA_MODULES", ("no_such_module_for_this_test",))
    assert callctl.unavailable_reason(on) == "not_installed" and not callctl.usable(on)
    monkeypatch.setattr(callctl, "EXTRA_MODULES", ("json",))
    assert callctl.unavailable_reason(on) == "models_missing" and not callctl.usable(on)
    monkeypatch.setattr(callctl, "_failure", "prepare_failed")
    assert callctl.unavailable_reason(on) == "prepare_failed"
    monkeypatch.setattr(callctl, "_failure", None)
    models.ready = lambda _s: True
    assert callctl.unavailable_reason(on) is None and callctl.usable(on)
    assert not callctl.usable(settings)  # off is off, whatever is installed


# --- two calls in a row that fail: the next rings are plain (spec section 10) ---------------------


def failing_child(reason):
    """A child whose call ends before `connected`, in one of the three ways that count as a failure."""
    if reason == "ring_failed":  # Telegram refuses the call request: the phone never rang
        child = FakeChild([], prelude=[("ready", {"v": 1})])
        child.end(reason)
    elif reason == "media_failed":  # the phone rang and was answered, but no media came
        child = FakeChild([], prelude=[("ready", {"v": 1}), ("ringing", {})])
        child.end(reason)
    else:  # child_died: the process vanishes after the phone was asked to ring
        child = FakeChild([], prelude=[("ready", {"v": 1}), ("ringing", {})])
        child.leave()
    return child


async def fail(env, reason):
    """Place one call that fails the given way. A call that never rang raises RingFailed: it still counts."""
    if reason == "ring_failed":
        with pytest.raises(ringer.RingFailed):
            await env.place(failing_child(reason))
    else:
        out = await env.place(failing_child(reason))
        assert out.reason == reason and not out.connected


async def connect(env):
    """Place one call that connects and ends in the ordinary way: the owner says nothing."""
    out = await env.place(FakeChild([SILENCE]))
    assert out.connected and out.reason == "silence"


@pytest.fixture
def can_call(env, monkeypatch):
    """`env` with everything else that two-way calling needs in place, so that only failures can stop it.
    `env.clock` is the time callctl sees, in seconds, and moves only when a test moves it."""
    monkeypatch.setattr(callctl, "EXTRA_MODULES", ("json",))
    monkeypatch.setattr(callctl, "_models", lambda: SimpleNamespace(ready=lambda _s: True))
    env.clock = [1000.0]
    monkeypatch.setattr(callctl, "_now", lambda: env.clock[0])
    assert callctl.usable(env.s)
    return env


def test_the_counted_reasons_are_real_codes_and_never_those_that_already_fall_back():
    assert callctl.FAILURE_REASONS == {"ring_failed", "media_failed", "child_died"}
    assert callctl.FAILURE_REASONS <= cp.CHILD_REASONS | cp.CORE_REASONS
    assert not callctl.FAILURE_REASONS & cp.FALLBACK_REASONS  # those degrade at once already
    assert "recent_failures" not in cp.CHILD_REASONS | cp.CORE_REASONS  # it is an audit reason, not an ending


@pytest.mark.parametrize("reason", sorted(callctl.FAILURE_REASONS))
async def test_two_failed_calls_in_a_row_stop_two_way_calling(can_call, reason):
    env = can_call
    await fail(env, reason)
    assert callctl.usable(env.s) and callctl.unavailable_reason(env.s) is None  # one is not enough
    await fail(env, reason)
    assert not callctl.usable(env.s)
    assert callctl.unavailable_reason(env.s) == "recent_failures"
    assert callctl.unavailable_reason(env.s) == "recent_failures"  # asking does not use it up
    assert env.plain == []  # the failed calls themselves were not rung a second time


@pytest.mark.parametrize(
    ("first", "second"),
    [("ring_failed", "media_failed"), ("media_failed", "child_died"), ("child_died", "ring_failed")],
)
async def test_the_three_reasons_count_together(can_call, first, second):
    await fail(can_call, first)
    await fail(can_call, second)
    assert callctl.unavailable_reason(can_call.s) == "recent_failures"


async def test_one_failure_then_a_connected_call_keeps_two_way_calling(can_call):
    env = can_call
    await fail(env, "media_failed")
    await connect(env)
    await fail(env, "media_failed")  # the second failure, but not in a row with the first
    assert callctl.usable(env.s)


async def test_a_connected_call_resets_the_count(can_call):
    env = can_call
    await fail(env, "media_failed")
    await fail(env, "child_died")
    assert not callctl.usable(env.s)
    await connect(env)  # place() can still be called by hand: the count restarts from zero
    assert callctl.usable(env.s)
    await fail(env, "ring_failed")
    assert callctl.usable(env.s)  # one failure again, not three
    await fail(env, "ring_failed")
    assert not callctl.usable(env.s)


async def test_a_call_that_dies_after_connecting_is_not_a_failure(can_call):
    env = can_call
    for _ in range(3):
        out = await env.place(FakeChild([DIE]))
        assert out.reason == "child_died" and out.connected
    assert callctl.usable(env.s)  # the same code that counts before `connected` does not count after it


async def test_a_normal_hang_up_does_not_count(can_call):
    env = can_call
    for _ in range(3):
        child = FakeChild([])
        child.on_send = lambda cmd, child=child: child.end("owner_hung_up") if cmd.get("listen") else None
        out = await env.place(child)
        assert out.reason == "owner_hung_up" and out.connected
    assert callctl.usable(env.s)


@pytest.mark.parametrize("reason", ["declined", "busy", "no_answer"])
async def test_a_decline_a_busy_phone_and_no_answer_do_not_count(can_call, reason):
    env = can_call

    async def ends_that_way():
        child = FakeChild([], prelude=[("ready", {"v": 1}), ("ringing", {})])
        child.end(reason)
        out = await env.place(child)
        assert out.reason == reason and not out.connected

    for _ in range(3):
        await ends_that_way()
    assert callctl.usable(env.s)
    # nor do they clear a count: they say nothing about the media, so only a connected call resets it
    await fail(env, "media_failed")
    await ends_that_way()
    await fail(env, "media_failed")
    assert callctl.unavailable_reason(env.s) == "recent_failures"


@pytest.mark.parametrize(
    "reason", sorted((cp.CHILD_REASONS | cp.CORE_REASONS) - callctl.FAILURE_REASONS)
)  # includes the reasons that fall back to the plain ring: they degrade already and do not count
async def test_no_other_reason_counts_even_before_connected(can_call, monkeypatch, reason):
    async def run(self, spawn_child):
        return callctl.Outcome(reason, 0, 0, False)

    monkeypatch.setattr(callctl._Call, "run", run)
    for _ in range(3):
        with contextlib.suppress(ringer.RingFailed):  # a call that never rang and does not fall back raises
            await can_call.place(FakeChild())
    assert callctl.usable(can_call.s)


async def test_a_call_that_is_halted_is_not_counted(can_call):
    env = can_call
    for _ in range(2):
        child = FakeChild([], prelude=[("ready", {"v": 1})])
        task = asyncio.ensure_future(env.place(child))
        await until(child.q.empty)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert callctl.usable(env.s)


async def test_two_way_calling_resumes_after_the_cool_down_and_the_next_call_is_a_probe(can_call):
    env, now = can_call, can_call.clock
    await fail(env, "media_failed")
    await fail(env, "media_failed")
    now[0] += callctl.COOL_DOWN_SECONDS - 1
    assert callctl.unavailable_reason(env.s) == "recent_failures"  # one second short
    now[0] += 1
    assert callctl.usable(env.s)
    await fail(env, "media_failed")  # the probe fails: paused again, for a whole cool-down
    assert callctl.unavailable_reason(env.s) == "recent_failures"
    now[0] += callctl.COOL_DOWN_SECONDS - 1
    assert callctl.unavailable_reason(env.s) == "recent_failures"
    now[0] += 1
    assert callctl.usable(env.s)
    await connect(env)  # this probe connects: the count is cleared, so a failure is the first of two again
    await fail(env, "media_failed")
    assert callctl.usable(env.s)


def test_a_missing_part_is_named_before_recent_failures(env, monkeypatch):
    monkeypatch.setattr(callctl, "_streak", callctl.FAILURE_LIMIT)
    monkeypatch.setattr(callctl, "_last_failure", callctl._now())
    models = SimpleNamespace(ready=lambda _s: False)
    monkeypatch.setattr(callctl, "_models", lambda: models)
    monkeypatch.setattr(callctl, "EXTRA_MODULES", ("no_such_module_for_this_test",))
    assert callctl.unavailable_reason(env.s) == "not_installed"
    monkeypatch.setattr(callctl, "EXTRA_MODULES", ("json",))
    monkeypatch.setattr(callctl, "_failure", "prepare_failed")
    assert callctl.unavailable_reason(env.s) == "prepare_failed"
    monkeypatch.setattr(callctl, "_failure", None)
    assert callctl.unavailable_reason(env.s) == "models_missing"
    models.ready = lambda _s: True
    assert callctl.unavailable_reason(env.s) == "recent_failures"


def test_the_modules_looked_for_are_the_calls_extra_and_none_is_imported(settings):
    assert set(callctl.EXTRA_MODULES) >= {"pytgcalls", "ntgcalls", "faster_whisper", "kokoro_onnx"}
    code = (
        "import sys, ahmad.core.callctl, ahmad.server\n"
        "heavy = ('pytgcalls', 'ntgcalls', 'faster_whisper', 'kokoro_onnx', 'numpy', 'onnxruntime')\n"
        "print(sorted(m for m in heavy if m in sys.modules))\n"
    )
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120, check=True
    )
    assert out.stdout.strip() == "[]"


async def test_prepare_remembers_a_fixed_code_and_never_raises_or_repeats_the_error(
    settings, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)

    def fail(error):
        def prepare(_s):
            raise error

        return SimpleNamespace(prepare=prepare, ready=lambda _s: False)

    monkeypatch.setattr(callctl, "_models", lambda: fail(studio.Failed(f"bad file {MARKER}")))
    await callctl.prepare(settings)
    assert callctl._failure == "models_missing"
    monkeypatch.setattr(callctl, "_models", lambda: fail(RuntimeError(f"disk {MARKER}")))
    await callctl.prepare(settings)
    assert callctl._failure == "prepare_failed"
    monkeypatch.setattr(callctl, "_models", lambda: SimpleNamespace(prepare=lambda _s: None))
    await callctl.prepare(settings)
    assert callctl._failure is None
    assert MARKER not in caplog.text


# --- the child process ----------------------------------------------------------------------------


def test_child_env_has_no_secret_keys(monkeypatch):
    secrets = {
        "NVIDIA_API_KEY": "nvapi-secret",
        "TELEGRAM_BOT_TOKEN": "123:bot",
        "TELEGRAM_RINGER_API_HASH": "hash",
        "TELEGRAM_RINGER_SESSION": "session",
        "ANTHROPIC_API_KEY": "sk-ant-secret",
        "AHMAD_CALLS": "1",
        "PYTHONPATH": "C:\\elsewhere",
    }
    for k, v in secrets.items():
        monkeypatch.setenv(k, v)
    env = callctl.child_env()
    assert not set(secrets) & set(env)
    assert set(env) - {"HF_HUB_OFFLINE", "PYTHONUTF8"} <= set(brains_module.CHILD_ENV)
    assert env["HF_HUB_OFFLINE"] == "1" and env["PYTHONUTF8"] == "1"


def test_child_finds_the_env_file_with_only_the_scrubbed_environment(tmp_path, monkeypatch):
    """The child is given no key, so it must read ahmad.env from the profile folder like core does."""
    home = tmp_path / "profile"
    (home / ".ahmad").mkdir(parents=True)
    (home / ".ahmad" / "ahmad.env").write_text(
        "AHMAD_CALLS=1\nTELEGRAM_RINGER_API_ID=4242\n", encoding="utf-8"
    )
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOMEDRIVE", home.drive)
    monkeypatch.setenv("HOMEPATH", str(home)[len(home.drive) :])
    env = callctl.child_env()
    assert env["USERPROFILE"] == str(home)
    code = (
        "from ahmad.core.config import Settings\n"
        "s = Settings()\n"
        "print(s.ahmad_calls, s.telegram_ringer_api_id)\n"
    )
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-X", "utf8", "-c", code],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert out.stdout.split() == ["True", "4242"], out.stderr[-500:]


async def test_spawn_starts_the_child_the_way_section_4_says(settings, monkeypatch):
    seen = {}

    async def fake_exec(*args, **kwargs):
        seen["args"], seen["kwargs"] = args, kwargs
        return SimpleNamespace(stdin=None, stdout=None, pid=1)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-secret")
    await callctl.spawn(settings)
    assert seen["args"] == (sys.executable, "-P", "-X", "utf8", "-m", "ahmad.core.callproc")
    k = seen["kwargs"]
    assert k["stdin"] == asyncio.subprocess.PIPE and k["stdout"] == asyncio.subprocess.PIPE
    assert k["stderr"] == asyncio.subprocess.DEVNULL  # whatever it writes there could hold anything
    assert k["env"] == callctl.child_env() and "NVIDIA_API_KEY" not in k["env"]
    assert k["cwd"] == settings.ahmad_work
    assert k["creationflags"] == subprocess.CREATE_NO_WINDOW


async def test_the_real_process_wrapper_reads_writes_waits_and_survives_a_dead_child(settings, monkeypatch):
    script = 'import sys\nprint(\'{"event":"ready","v":1}\', flush=True)\nsys.stdin.readline()\n'
    monkeypatch.setattr(callctl, "_command", lambda: [sys.executable, "-c", script])
    child = await callctl.spawn(settings)
    assert cp.decode_event(await asyncio.wait_for(child.readline(), 60)) == {"event": "ready", "v": 1}
    child.send(cp.encode({"hangup": True}))
    assert await asyncio.wait_for(child.wait(), 30) == 0
    assert await child.readline() == b""
    child.send(cp.encode({"hangup": True}))  # the child is gone: neither of these may raise
    child.kill()


# --- the owner calls Ahmad ---------------------------------------------------------------------------------

TAKEN = [("ready", {"v": 1}), ("incoming", {}), ("connected", {})]


def answer(env, child, picked=lambda: None):
    async def spawn(_s):
        return child

    return callctl.answer(env.s, env.conn, env.a, hold=env.held.append, picked=picked, spawn=spawn)


async def test_the_owner_calls_and_talks_and_a_yes_answers_nothing(env):
    n = await pending(env.a)
    env.a.open = ("approval", n)  # asked at the laptop: a voice on a call must not answer it
    picked = []
    child = FakeChild(["yes", "tell me a joke please", "bye"], prelude=TAKEN)
    out = await answer(env, child, lambda: picked.append(1))
    assert child.says()[0] == ("hello", True) and child.says()[-1] == ("goodbye", False)
    assert (out.reason, out.connected, out.exchanges, picked) == ("said_bye", True, 3, [1])
    assert decided(env.conn, n)["decided"] is None and env.handled == []
    assert [r[0] for r in rows(env.conn)] == ["call received", "call answered", "call ended"]
    assert env.plain == [] and not ringer.lock.locked()


async def test_while_halted_a_call_is_refused(env):
    store.set_state(env.conn, "halt", "1")
    child = FakeChild(prelude=TAKEN[:2])
    out = await answer(env, child, lambda: pytest.fail("not taken"))
    assert out.reason == "halted" and child.sent == [{"hangup": True}]


async def test_waiting_has_no_limit_and_leaves_no_row_when_it_is_stopped(env, monkeypatch):
    monkeypatch.setattr(cp, "HARD_LIMIT_SECONDS", 0.05)
    child = FakeChild(prelude=TAKEN[:1])
    task = asyncio.ensure_future(answer(env, child))
    await asyncio.sleep(0.2)
    assert not task.done() and ringer.lock.locked()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert child.killed and not ringer.lock.locked() and rows(env.conn) == []


async def test_a_call_from_the_owner_has_the_hard_limit(env, monkeypatch):
    monkeypatch.setattr(cp, "HARD_LIMIT_SECONDS", 0.1)
    child = FakeChild(prelude=TAKEN[:2], stubborn=True)
    out = await asyncio.wait_for(answer(env, child), 5)
    assert out.reason == "hard_limit" and child.killed


@pytest.mark.parametrize("prelude", [TAKEN[:1], TAKEN[:2]])
async def test_a_failed_wait_never_rings_back_and_never_pauses_the_calls_of_ahmad(env, prelude, monkeypatch):
    monkeypatch.setattr(callctl, "_streak", 0)
    for _ in range(callctl.FAILURE_LIMIT + 1):
        child = FakeChild(prelude=prelude)
        child.leave()
        out = await answer(env, child)
        assert out.reason in ("child_died", "child_died_early")
    assert callctl._streak == 0 and env.plain == []


async def test_the_waiting_child_is_started_with_its_switch(settings, monkeypatch):
    seen = []

    async def fake_exec(*args, **_kw):
        seen.append(args)
        return SimpleNamespace(stdin=None, stdout=None, pid=1)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    await callctl.spawn(settings)
    await callctl.spawn_waiting(settings)
    assert seen[1] == (*seen[0], "--answer")


async def test_a_child_that_never_picks_up_is_killed(env, monkeypatch):
    monkeypatch.setattr(cp, "READY_SECONDS", 0.1)
    monkeypatch.setattr(cp, "RING_SECONDS", 0.05)
    child = FakeChild(prelude=TAKEN[:2])
    out = await asyncio.wait_for(answer(env, child), 5)
    assert out.reason == "ready_timeout" and child.killed


# --- a call the owner asked for ---------------------------------------------------------------------------


async def test_a_call_with_no_approval_opens_with_hello_and_a_first_yes_approves_nothing(env):
    n = await pending(env.a)
    child = FakeChild(["yes", SILENCE])
    await env.place(child, approvals=[])
    assert child.says()[0] == ("hello", True) and env.handled == [] and n in env.a.gate.waiting()


async def test_a_call_the_owner_asked_for_never_becomes_a_silent_ring(env):
    async def broken(_s):
        raise OSError

    with pytest.raises(ringer.RingFailed):
        await callctl.place(
            env.s, env.conn, env.a, approvals=[], urgent=False, hold=env.held.append, spawn=broken
        )
    assert env.plain == []


async def test_a_turn_that_failed_is_held_for_the_laptop_when_the_owner_hangs_up_first(env, monkeypatch):
    async def hear(text, verified, trace=None, texted=False, call=False):
        raise RuntimeError("boom")
        yield

    monkeypatch.setattr(env.a, "hear", hear)
    child = FakeChild(["yes"])
    child.on_send = lambda cmd: child.end("owner_hung_up") if "speak" in cmd else None
    await env.place(child)
    assert env.held == [f"Answer to your call: {callctl.WENT_WRONG}"]


# --- a call set for a time --------------------------------------------------------------------------------

WHY = ("Hey, it's Ahmad, calling about the dentist.", "I tried to call you, about the dentist.")


async def test_a_call_set_for_a_time_opens_with_why(env):
    child = FakeChild([SILENCE])
    await env.place(child, approvals=[], why=WHY)
    assert child.says()[0] == (WHY[0], True) and env.held == []
    assert env.a.history[-1]["content"] == WHY[0] and env.a.history[-1]["private"]  # for a follow-up


@pytest.mark.parametrize(
    "child",
    [
        lambda: FakeChild(
            prelude=[("ready", {"v": 1}), ("ringing", {}), ("ended", {"reason": "no_answer", "seconds": 0})]
        ),
        lambda: FakeChild(mute=lambda _text: True, on_send=None, prelude=[*START, ("silence", {})]),
    ],
    ids=["never picked up", "not heard through"],
)
async def test_why_is_held_once_when_it_is_not_heard(env, child):
    await env.place(child(), approvals=[], why=WHY)
    assert env.held == [WHY[1]]


async def test_why_is_held_when_a_halt_cuts_the_ringing(env):
    child = FakeChild(prelude=[("ready", {"v": 1}), ("ringing", {})])
    task = asyncio.ensure_future(env.place(child, approvals=[], why=WHY))
    env.a.track(task)
    await until(child.q.empty)
    env.a.halt()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert env.held == [WHY[1]]
