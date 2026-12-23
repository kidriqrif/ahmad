"""Two-way calls, end to end across the real process boundary (spec/SPEC-calls.md, stage 2).

Core is the real thing here: the real callctl.place, the real callctl.spawn, a real Assistant, the real
JSON-line protocol over real pipes. The child is a real Python process too, running the real callproc.main()
and the real call code. Only the edges are fake, and they are faked inside the child by a small wrapper
script that exists only in this file: Telegram (a scripted FakePhone instead of open_phone) and the speech
models (a fake callaudio.Voice that renders silence and "hears" a script). Production code has no switch
that could do this: the wrapper swaps the objects after import, and then runs os._exit(callproc.main()) just
as the real `__main__` guard does.

Nothing here touches the network, Telegram, a sound device or a model. The real ahmad.env is never read: the
profile folder, and so Settings(), point into the test's temporary folder."""

import asyncio
import contextlib
import json
import logging
import sys
from pathlib import Path

import pytest
from fakephone import CallDeclined, FakeClient, install, ringer_settings

from ahmad.assistant import Assistant
from ahmad.core import callctl, callproc, ringer, store
from ahmad.core import callproto as cp
from ahmad.policy import Action

ROOT = Path(__file__).resolve().parents[1]
MARKER = "zebra quartz marmalade"  # a transcript nobody could mistake for anything else
SAFETY_SECONDS = 40  # a net so that a stuck child cannot hang the suite: every test takes a few seconds
# The child's own hard limit is set to this, with this much grace, for the tests of the timer thread. The
# event loop's watchdog then ends a healthy child at 3 s, so the timer (4 s) only wins if the loop is blocked.
HARD, GRACE = 4, 1

# The child. argv[1] is the path of a JSON plan. Everything the child does that a test wants to see goes to
# the trace file, one line at a time and closed at once, because os._exit() skips every flush. The transcript
# is never written to the trace.
WRAPPER = r'''
import asyncio, functools, json, logging, os, sys, time
from pathlib import Path

with open(sys.argv[1], encoding="utf-8") as f:
    plan = json.load(f)

# In the real child standard error goes to nowhere. Here it goes to a file, so that the test can look at it.
os.dup2(os.open(plan["stderr"], os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)), 2)
handler = logging.FileHandler(plan["log"], encoding="utf-8")
logging.basicConfig(level=logging.DEBUG, handlers=[handler], force=True)
print("stderr-sentinel", file=sys.stderr, flush=True)
logging.getLogger("wrapper").info("log-sentinel")


def note(*fields):
    with open(plan["trace"], "a", encoding="utf-8") as f:
        f.write(json.dumps(fields) + "\n")


sys.path.insert(0, plan["tests"])
from fakephone import FakePhone

from ahmad.core import callaudio, callproc, callproto

callproc.TICK = 0.01
callproto.SETTLE_SECONDS = 0.01
for name, value in plan["limits"].items():
    setattr(callproto, name, value)


class Voice:
    """Stands in for callaudio.Voice: no Kokoro, no Whisper. It 'hears' the owner's lines of the plan."""

    def __init__(self, models, voice):
        note("voice")

    def render(self, key):
        note("render", key)
        return b"\x01\x00" * 240 * 5  # 50 ms of 24 kHz audio

    def speak(self, text):
        note("speak")  # never the words
        return b"\x01\x00" * 240 * 5

    async def listen(self, pcm_in, *, start_timeout, max_seconds):
        note("listen")
        logging.getLogger("wrapper").info("mid-call-log-sentinel")  # proves the capture still works mid-call
        print("mid-call-stderr-sentinel", file=sys.stderr, flush=True)
        return plan["owner"].pop(0) if plan["owner"] else None  # None: nobody spoke


class Phone(FakePhone):
    async def incoming(self):
        note("incoming")  # and the owner calls at once

    async def dial(self):
        note("dial")
        if plan["wedge"] == "dial":
            time.sleep(3600)  # blocks the whole event loop: only the timer thread can end the child now
        await super().dial()

    async def hang_up(self):
        note("hang_up")
        await super().hang_up()

    async def close(self):
        note("close", len(self.sent))
        await super().close()


async def open_phone(s):
    note("open_phone")
    if plan["wedge"] == "open":
        time.sleep(3600)
    return Phone()


callaudio.Voice = Voice  # callproc imports callaudio only when it needs the voice, so this is what it finds
# run() binds its open_phone as a default argument when the module loads, so the name cannot just be swapped
callproc.run = functools.partial(callproc.run, open_phone=open_phone)
note("module", callproc.__file__)
note("home", str(Path.home()))  # where Settings() looks for ahmad.env
code = callproc.main()
note("main_returned", code)
os._exit(code)  # as the real __main__ guard does: no interpreter shutdown, a reader thread still blocked
'''


class Tap:
    """The real child process as place() sees it, plus a record of what crossed the pipes. Only event names,
    keys and codes are kept, never the text of a `heard` event."""

    def __init__(self, inner):
        self.inner = inner
        self.events: list[str] = []
        self.ended: dict | None = None  # the `ended` event the child sent, when it sent one
        self.commands: list[dict] = []
        self.kills = 0
        self.code: int | None = None  # the exit code of the process

    async def readline(self) -> bytes:
        line = await self.inner.readline()
        with contextlib.suppress(cp.ProtocolError):  # the end of the output is not an event
            event = cp.decode_event(line)
            self.events.append(event["event"])
            if event["event"] == "ended":
                self.ended = event
        return line

    def send(self, line: bytes) -> None:
        self.commands.append(cp.decode_command(line))
        self.inner.send(line)

    def kill(self) -> None:
        self.kills += 1
        self.inner.kill()

    async def wait(self) -> int:
        self.code = await self.inner.wait()
        return self.code

    def says(self) -> list[tuple[str, bool]]:
        """The key of each fixed line core sent, or the words of its free text."""
        return [(c.get("say", c.get("speak")), c["listen"]) for c in self.commands if "hangup" not in c]


class Bench:
    """One test's world: core with a real Assistant, the real spawn pointed at the wrapper, and a record of
    what the plain ring (which here only records) was asked."""

    def __init__(self, s, conn, a, tmp_path, monkeypatch):
        self.s, self.conn, self.a, self.tmp, self.monkeypatch = s, conn, a, tmp_path, monkeypatch
        self.held: list[str] = []
        self.plain: list[bool] = []  # one entry for each plain ring: whether the lock was held while it ran
        self.handled: list[str] = []  # what an approved action would have done
        self.runs = 0
        self.dir: Path = tmp_path
        self.tap: Tap | None = None
        a.gate.register("message.contact", self._handler)

        async def ring_locked(_s, **_kw):
            self.plain.append(ringer.lock.locked())

        # a fresh lock: one that was waited on belongs to the event loop of its own test
        monkeypatch.setattr(ringer, "lock", asyncio.Lock())
        monkeypatch.setattr(ringer, "configured", lambda _s: True)
        monkeypatch.setattr(ringer, "ring_locked", ring_locked)  # an unexpected fallback builds no client
        monkeypatch.setattr(callctl, "_failure", None)

    async def _handler(self, act):
        self.handled.append(act.target)
        return "sent"

    async def pending(self, target="Sam") -> int:
        out = await self.a.gate.run(
            Action("message.contact", target=target, summary=f"message {target}", urgent=True)
        )
        return out.approval

    def decided(self, n: int):
        return self.conn.execute("SELECT decided, decision FROM approvals WHERE id=?", (n,)).fetchone()

    async def call(
        self, owner=(), *, urgent=True, approvals=(1,), wedge=None, limits=None, tracked=False, incoming=False
    ) -> callctl.Outcome:
        """Place one call with the real place() and a real child. `owner` is what the owner says, one item
        for each time the child listens (None: nobody speaks). `wedge` blocks the child's event loop at
        "open" (before ready) or "dial" (after ringing). `tracked` registers the call task with the
        assistant, as Server.ring_owner does, so that a halt can find it."""
        self.runs += 1
        self.dir = self.tmp / f"child{self.runs}"
        self.dir.mkdir()
        plan = {
            "owner": list(owner),
            "wedge": wedge,
            "limits": limits or {},
            "tests": str(ROOT / "tests"),
            "trace": str(self.dir / "trace.jsonl"),
            "stderr": str(self.dir / "stderr.txt"),
            "log": str(self.dir / "log.txt"),
        }
        plan_file = self.dir / "plan.json"
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        command = [sys.executable, "-X", "utf8", "-c", WRAPPER, str(plan_file)]
        self.monkeypatch.setattr(callctl, "_command", lambda: command)  # the real spawn, a test child

        async def spawn(s):
            self.tap = Tap(await callctl.spawn(s))
            return self.tap

        async def spawn_waiting(s):
            self.tap = Tap(await callctl.spawn_waiting(s))
            return self.tap

        coro = (
            callctl.answer(
                self.s,
                self.conn,
                self.a,
                hold=self.held.append,
                picked=lambda: None,
                spawn=spawn_waiting,
            )
            if incoming
            else callctl.place(
                self.s,
                self.conn,
                self.a,
                approvals=list(approvals),
                urgent=urgent,
                hold=self.held.append,
                spawn=spawn,
            )
        )
        if tracked:
            task = asyncio.ensure_future(coro)
            self.a.track(task)
            self.task = task
            return await asyncio.wait_for(task, SAFETY_SECONDS)
        return await asyncio.wait_for(coro, SAFETY_SECONDS)

    # -- what the child did (its own record) --

    @property
    def trace(self) -> list[list]:
        path = self.dir / "trace.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def names(self) -> list[str]:
        return [t[0] for t in self.trace]

    def spoken(self) -> list[str]:
        """What the child rendered after it had dialled: the key of each fixed line it said, "speak" for free
        text (it rendered both opening lines before that, to have them ready)."""
        trace = self.trace
        start = [t[0] for t in trace].index("dial") + 1 if "dial" in self.names() else len(trace)
        return [t[-1] for t in trace[start:] if t[0] in ("render", "speak")]

    def child_files(self) -> tuple[str, str]:
        """What the child wrote to standard error and to its own log (the wrapper makes both exist)."""
        return (
            (self.dir / "stderr.txt").read_text(encoding="utf-8", errors="replace"),
            (self.dir / "log.txt").read_text(encoding="utf-8", errors="replace"),
        )

    def audit_rows(self, *decisions):
        q = self.conn.execute("SELECT decision, detail FROM audit WHERE kind='message.owner' ORDER BY id")
        out = [(r["decision"], json.loads(r["detail"]) if r["detail"] else {}) for r in q]
        return [r for r in out if not decisions or r[0] in decisions]

    def audit_dump(self) -> str:
        return json.dumps([tuple(r) for r in self.conn.execute("SELECT * FROM audit")])


@pytest.fixture
def bench(settings, conn, brains, tmp_path, monkeypatch):
    """The settings point into tmp_path, and so does the child's idea of the profile folder: the real
    ahmad.env of whoever runs the tests is never read (by the child, which reads Settings() itself)."""
    home = tmp_path / "profile"
    home.mkdir()
    for name, value in {
        "USERPROFILE": str(home),
        "HOMEDRIVE": home.drive,
        "HOMEPATH": str(home)[len(home.drive) :],
        "PROGRAMDATA": str(tmp_path / "programdata"),
    }.items():
        monkeypatch.setenv(name, value)
    s = settings.model_copy(update={"ahmad_calls": True})
    return Bench(s, conn, Assistant(s, conn, brains), tmp_path, monkeypatch)


def assert_clean_exit(bench: Bench) -> None:
    """The child said `ended` once and last, hung up and disconnected before it ended, and left with exit code
    0. A crash on the way out of the process (0xC0000005, which is 3221225477) would be a different code."""
    tap = bench.tap
    assert tap.events[-1] == "ended" and tap.events.count("ended") == 1
    assert tap.code == 0 and tap.kills == 0
    names = bench.names()
    assert names.index("hang_up") < names.index("close") < names.index("main_returned")
    assert names[-1] == "main_returned" and bench.trace[-1][1] == 0


# --- a whole call --------------------------------------------------------------------------------------


async def test_a_two_way_exchange_across_the_process_boundary(bench):
    n = await bench.pending()
    out = await bench.call(["tell me a joke please", "yes", None], approvals=[n])
    tap = bench.tap
    # what crossed the pipes, in order: the child's events, then core's commands
    assert tap.events[:3] == ["ready", "ringing", "connected"] and tap.events[-2:] == ["spoke", "ended"]
    assert tap.events.count("heard") == 2 and tap.events.count("silence") == 1
    q = bench.a.gate.ask(n, call=True)
    says = tap.says()
    assert says[:2] == [("alert_urgent", False), (q, True)]
    assert says[-2:] == [("sent", True), ("goodbye", False)]
    assert (q, True) in says[2:]  # put again after the joke
    assert tap.commands[-1] == {"hangup": True}
    assert bench.spoken()[0] == "alert_urgent" and bench.spoken()[-1] == "goodbye"
    assert "speak" in bench.spoken()  # free text was rendered in the child
    assert tap.ended["reason"] == "hangup_by_core"  # the child's own word for it; core says why
    assert (out.reason, out.exchanges, out.connected) == ("silence", 2, True)
    assert bench.audit_rows() == [
        ("call placed", {"approvals": [n]}),
        ("call answered", {}),
        ("call ended", {"reason": "silence", "seconds": out.seconds, "exchanges": 2}),
    ]
    assert bench.held == []  # everything was heard
    assert bench.decided(n)["decision"] == "approved" and bench.handled == ["Sam"]
    assert bench.plain == []  # no second ring
    assert not ringer.lock.locked()
    assert_clean_exit(bench)
    assert Path(next(t[1] for t in bench.trace if t[0] == "module")).resolve().is_relative_to(ROOT)
    home = Path(next(t[1] for t in bench.trace if t[0] == "home"))
    assert home == bench.tmp / "profile"  # the child's Settings() looks here, not in the real profile
    assert next(t[1] for t in bench.trace if t[0] == "close") > 0  # audio really was sent to the phone


async def test_a_calm_alert_opens_with_the_calm_line_in_the_real_child(bench):
    await bench.call([None], urgent=False)
    assert bench.tap.says()[0] == ("alert_calm", False)
    assert bench.spoken() == ["alert_calm", "sorted", "goodbye"]
    assert_clean_exit(bench)


# --- a spoken no, a stop word and a goodbye ------------------------------------------------------------


async def test_a_spoken_no_rejects_only_the_one_read_out(bench):
    first, second = await bench.pending("A"), await bench.pending("B")
    out = await bench.call(["no", None], approvals=[first, second])
    assert bench.a.gate.ask(second, call=True) in bench.tap.says()[2][0]
    assert bench.decided(first)["decision"] == "rejected"
    assert bench.decided(second)["decided"] is None
    assert bench.handled == [] and out.reason == "silence"
    assert_clean_exit(bench)


async def test_a_stop_word_does_not_halt_and_bye_hangs_up(bench):
    out = await bench.call(["stop everything", "bye"], tracked=True)
    assert out.reason == "said_bye" and out.exchanges == 2
    assert not store.is_halted(bench.conn) and bench.held == []
    assert bench.spoken() == ["alert_urgent", "sorted", "no_stop", "goodbye"]
    assert_clean_exit(bench)


# --- the child's own hard stop -------------------------------------------------------------------------


async def test_the_timer_thread_ends_a_wedged_child_after_ringing_and_the_lock_is_free(bench):
    """The child's event loop is blocked in dial(), after `ringing` went out: only the timer thread, which
    writes `ended` and calls os._exit(4), can end it. No hang-up and no disconnect happen on this path."""
    out = await bench.call([], wedge="dial", limits={"HARD_LIMIT_SECONDS": HARD, "EXIT_GRACE_SECONDS": GRACE})
    tap = bench.tap
    assert tap.events == ["ready", "ringing", "ended"]
    assert tap.ended["reason"] == "max_time"  # the phone may have rung, so it is not an internal error
    assert tap.code == 4 and tap.kills == 0  # the timer's exit code; core did not have to kill it
    assert (out.reason, out.connected, out.exchanges) == ("max_time", False, 0)
    assert bench.audit_rows() == [
        ("call placed", {"approvals": [1]}),
        ("call ended", {"reason": "max_time", "seconds": 0, "exchanges": 0}),
    ]
    assert bench.plain == []  # the phone may have rung: no second ring
    assert not {"hang_up", "close", "main_returned"} & set(bench.names())  # os._exit skipped all of it
    assert bench.names()[-1] == "dial"
    # the lock was let go, so the next plain ring can take it and run inside it
    assert not ringer.lock.locked()
    await asyncio.wait_for(ringer.ring(bench.s), 5)
    assert bench.plain == [True] and not ringer.lock.locked()


async def test_a_child_wedged_before_ringing_is_ended_by_the_timer_and_falls_back_once(bench):
    out = await bench.call([], wedge="open", limits={"HARD_LIMIT_SECONDS": HARD, "EXIT_GRACE_SECONDS": GRACE})
    tap = bench.tap
    assert tap.events == ["ended"]  # never ready, never ringing
    assert tap.ended["reason"] == "internal_error"  # the only thing the child may say before ringing
    assert tap.code == 4
    assert (out.reason, out.connected) == ("internal_error", False)
    assert bench.audit_rows() == [("call ended", {"reason": "internal_error", "seconds": 0, "exchanges": 0})]
    assert bench.plain == [True]  # the plain ring ran once, inside the lock, after the child was gone
    assert not ringer.lock.locked()
    await asyncio.wait_for(ringer.ring(bench.s), 5)
    assert bench.plain == [True, True]


# --- privacy -------------------------------------------------------------------------------------------


async def test_what_the_owner_said_is_in_no_log_no_audit_row_and_no_output_of_the_child(bench, caplog):
    caplog.set_level(logging.DEBUG)  # the root logger: everything core logs while the call runs
    n = await bench.pending()
    out = await bench.call([f"{MARKER} one", f"{MARKER} two", None], approvals=[n])
    assert out.exchanges == 2 and out.reason == "silence"
    assert bench.tap.events.count("heard") == 2  # it really did cross the pipe: core had it in memory
    messages = " ".join(r.getMessage() for r in caplog.records)
    for text in (caplog.text, messages, bench.audit_dump(), repr(out), repr(bench.audit_rows())):
        assert MARKER not in text and "marmalade" not in text
    stderr, log = bench.child_files()
    # both captures still work in the middle of the call (main() did not replace them), so empty means clean
    assert "mid-call-stderr-sentinel" in stderr and "mid-call-log-sentinel" in log
    assert MARKER not in stderr and MARKER not in log
    assert MARKER not in (bench.dir / "trace.jsonl").read_text(encoding="utf-8")
    assert_clean_exit(bench)


# --- the Telegram client is disconnected before the child leaves ---------------------------------------


class QuietVoice:
    def render(self, key):
        return b"\x01\x00" * 240 * 2

    async def listen(self, pcm_in, *, start_timeout, max_seconds):
        return None


class BrokenVoice(QuietVoice):
    def render(self, key):
        raise RuntimeError("no audio")


EXIT_PATHS = {
    "core_hangs_up": "hangup_by_core",
    "stdin_closes": "hangup_by_core",
    "owner_hangs_up": "owner_hung_up",
    "owner_declines": "declined",
    "call_runs_out": "max_time",
    "voice_fails": "audio_failed",
    # spec section 4.2: before "ringing" the child sends only not_signed_in, not_configured, models_missing,
    # audio_failed or internal_error, so a hang-up that cuts the connect short ends as internal_error
    "hangup_while_connecting": "internal_error",
}


@pytest.mark.parametrize("path", EXIT_PATHS)
async def test_the_client_is_disconnected_before_ended_on_every_path_except_a_hard_kill(
    settings, monkeypatch, path
):
    """The real open_phone and TelegramPhone, on stand-in telethon and pytgcalls modules. The ringer's session
    is a StringSession, which lives in memory only: there is no file to leave locked or half written. This
    checks the other half of a clean exit: the connection is closed, once, before `ended` goes out."""
    calls = install(monkeypatch)
    client = FakeClient()
    monkeypatch.setattr(ringer, "client", lambda s, *, listen=False: client)
    monkeypatch.setattr(callproc, "TICK", 0.005)
    monkeypatch.setattr(cp, "SETTLE_SECONDS", 0.01)
    if path == "call_runs_out":
        monkeypatch.setattr(cp, "MAX_CALL_SECONDS", 0.05)
    if path == "hangup_while_connecting":

        async def never():
            await asyncio.Event().wait()

        client.connect = never  # the cancellation of a connect that never finishes must still disconnect
    commands: asyncio.Queue = asyncio.Queue()
    connected = asyncio.Event()
    ended: list[str] = []
    phones: list = []

    def emit(msg):
        if msg["event"] == "connected":
            connected.set()
        if msg["event"] == "ended":
            client.log.append("ended")
            ended.append(msg["reason"])

    async def opener(s):
        phone = await callproc.open_phone(s)
        phones.append(phone)
        if path == "owner_declines":
            calls.instances[-1].play_error = CallDeclined()
        return phone

    task = asyncio.ensure_future(
        callproc.run(
            ringer_settings(settings),
            commands=commands,
            emit=emit,
            open_phone=opener,
            voice=BrokenVoice() if path == "voice_fails" else QuietVoice(),
        )
    )
    if path == "hangup_while_connecting":
        commands.put_nowait(cp.encode({"hangup": True}))
    elif path in {"core_hangs_up", "stdin_closes", "owner_hangs_up"}:
        await asyncio.wait_for(connected.wait(), 5)
        if path == "core_hangs_up":
            commands.put_nowait(cp.encode({"say": "goodbye"}))
            commands.put_nowait(cp.encode({"hangup": True}))
        elif path == "stdin_closes":
            commands.put_nowait(None)
        else:
            phones[0].hung_up.set()
    assert await asyncio.wait_for(task, 10) == EXIT_PATHS[path]
    assert ended == [EXIT_PATHS[path]]
    assert client.log.count("disconnect") == 1  # closed, and not twice
    assert client.log.index("disconnect") < client.log.index("ended")  # before the last line goes out


async def test_the_owner_calls_ahmad_across_the_process_boundary(bench):
    out = await bench.call(["tell me a joke please", "bye"], incoming=True)
    assert bench.tap.events[:3] == ["ready", "incoming", "connected"]
    assert bench.tap.says()[0] == ("hello", True) and bench.tap.says()[-1] == ("goodbye", False)
    assert (out.reason, out.exchanges, out.connected) == ("said_bye", 2, True)
    names = bench.names()
    assert names.index("incoming") < names.index("voice") < names.index("dial")  # the models load only then
    assert bench.plain == [] and not ringer.lock.locked()
    assert_clean_exit(bench)
