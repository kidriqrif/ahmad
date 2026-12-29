import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from ahmad.core.store import set_state
from ahmad.policy import Action, Gate, level, load_rules, save_rule

DEFAULTS = {}


@pytest.mark.parametrize(
    ("kind", "details", "want"),
    [
        ("read.files", {}, 1),
        ("read.email", {}, 1),
        ("read.web", {}, 1),
        ("organise.newsletter", {}, 1),
        ("self.reminder", {}, 1),
        ("self.note", {}, 1),
        ("self.calendar", {}, 1),
        ("draft", {}, 1),
        ("shell.safe", {}, 1),
        ("venv.install", {}, 1),
        ("message.owner", {}, 1),
        ("reply.routine", {"approved_contact": True, "approved_template": True}, 2),
        ("reply.routine", {"approved_contact": True}, 3),
        ("reply.routine", {"approved_template": True}, 3),
        ("calendar.accept", {"trusted_sender": True, "owner_free": True}, 2),
        ("calendar.accept", {"trusted_sender": True}, 3),
        ("calendar.accept", {"owner_free": True}, 3),
        ("file.write_outside_work", {}, 2),
        ("message.contact", {}, 3),
        ("call.contact", {}, 3),
        ("text.contact", {}, 3),
        ("contact.new", {}, 3),
        ("money.pay", {}, 3),
        ("delete.irreversible", {}, 3),
        ("system.admin", {}, 3),
        ("skill.install", {}, 3),
        ("share.personal_data", {}, 3),
        ("post.public", {}, 3),
        ("something.unknown", {}, 3),
    ],
)
def test_kind_table(kind, details, want):
    assert level(Action(kind, details=details), rules=DEFAULTS) == want


@pytest.mark.parametrize(
    "kind",
    [
        "contact.new",
        "money.pay",
        "delete.irreversible",
        "system.admin",
        "skill.install",
        "share.personal_data",
        "post.public",
    ],
)
def test_floors_hold_against_rules_and_models(kind):
    assert level(Action(kind), suggested=1, rules={kind: 1, kind.split(".")[0] + ".*": 1}) == 3


def test_model_can_only_raise():
    assert level(Action("read.web"), suggested=3, rules=DEFAULTS) == 3
    assert level(Action("message.contact"), suggested=1, rules=DEFAULTS) == 3


def test_owner_rule_can_lower_an_unfloored_kind():
    assert level(Action("message.contact"), rules={"message.contact": 2}) == 2
    assert level(Action("organise.newsletter"), rules={"organise.*": 3}) == 3


def test_no_rule_skips_the_reply_and_invite_checks():
    assert level(Action("reply.routine"), rules={"reply.routine": 1}) == 3
    assert level(Action("calendar.accept"), rules={"calendar.accept": 1}) == 3
    ok = {"approved_contact": True, "approved_template": True}
    assert level(Action("reply.routine", details=ok), rules={"reply.routine": 1}) == 1


def test_bulk_and_untrusted_and_paused_raise():
    assert level(Action("organise.email", count=201), rules=DEFAULTS) == 2
    assert level(Action("organise.email", count=200), rules=DEFAULTS) == 1
    ok = {"approved_contact": True, "approved_template": True}
    assert level(Action("reply.routine", details=ok, provenance="untrusted"), rules=DEFAULTS) == 3
    assert level(Action("read.web", provenance="untrusted"), rules=DEFAULTS) == 1  # reading isn't outbound
    assert level(Action("read.web"), rules=DEFAULTS, paused=True) == 3


def test_rules_file(tmp_path):
    p = tmp_path / "autonomy.yaml"
    assert load_rules(p) == {}  # missing: defaults
    p.write_text(
        "rules:\n  - said: stop asking about newsletters\n    kind: organise.newsletter\n    level: 1\n"
    )
    assert load_rules(p) == {"organise.newsletter": 1}
    p.write_text("base: &b\n  level: 3\nrules:\n  - <<: *b\n    kind: organise.newsletter\n    level: 1\n")
    assert load_rules(p) == {"organise.newsletter": 1}  # YAML merge keys work; the explicit key wins
    bad_levels = [f"rules:\n  - kind: x\n    level: {v}\n" for v in ("0", "1.5", "true", '"1"')]
    twice = [
        "rules:\n  - kind: x\n    level: 3\n    level: 1\n",  # a key twice: which one did the owner mean?
        "rules:\n  - kind: x\n    level: 3\nrules:\n  - kind: x\n    level: 1\n",
        "rules:\n  - kind: x\n    level: 3\n  - kind: x\n    level: 1\n",  # the same kind twice
        "rules: " + "[" * 5000 + "]" * 5000 + "\n",  # nested too deep for the parser
    ]
    for bad in ("rules: [", "rules:\n  - kind: x\n", "- 1\n", "just words\n", *bad_levels, *twice):
        p.write_text(bad)
        assert load_rules(p) is None, bad
        assert level(Action("read.web"), rules=load_rules(p)) == 3  # never permissive


@pytest.fixture
def gate(settings, conn):
    g = Gate(conn, settings.ahmad_home / "autonomy.yaml")
    g.ran = []

    def handler(kind):
        async def h(a):
            g.ran.append(kind)
            return f"did {kind}"

        return h

    for k in ("read.web", "money.pay", "message.contact", "self.reminder"):
        g.register(k, handler(k))
    return g


async def test_gate_runs_level_1(gate, conn):
    out = await gate.run(Action("read.web", target="knee pain"))
    assert out.status == "ran" and gate.ran == ["read.web"]
    assert [r[0] for r in conn.execute("SELECT decision FROM audit")] == ["ran"]
    assert "knee" not in str([tuple(r) for r in conn.execute("SELECT * FROM audit")])  # kept for good


def test_a_search_opened_on_the_laptop_leaves_no_words():
    assert Action("act.open", "open https://www.google.com/search?q=knee+pain").logged == (
        "open https://www.google.com/search"
    )
    assert Action("act.open", "open https://example.com/#q=knee").logged == "open https://example.com/"
    assert Action("act.open", "open example.com/#q=knee").logged == "open example.com/"
    assert Action("act.open", "open budget#2025.pdf").logged == "open budget#2025.pdf"
    assert Action("act.open", "open notepad").logged == "open notepad"


async def test_injections_never_run(gate, conn):
    cases = [
        Action("message.contact", target="mr smith's address", provenance="untrusted"),  # email asks to send
        Action("skill.install", target="evil", provenance="untrusted"),  # web page says install a skill
        Action("delete.irreversible", target="backups", provenance="untrusted"),  # file says delete backups
    ]
    for a in cases:
        assert (await gate.run(a)).status in ("needs_approval", "unavailable")
    assert (await gate.run(Action("money.pay"), suggested=1)).status == "needs_approval"
    assert gate.ran == []
    decisions = {r[0] for r in conn.execute("SELECT decision FROM audit")}
    assert decisions <= {"needs_approval", "unavailable"}


async def test_mislabelling_gains_nothing(gate):
    # a Level 3 intent labelled read.web runs only the read.web handler
    await gate.run(Action("read.web", target="send the money"))
    assert gate.ran == ["read.web"]


async def test_halt_and_pause_refuse(gate, conn):
    set_state(conn, "autonomy_paused", "1")
    assert (await gate.run(Action("self.reminder"))).status == "needs_approval"
    set_state(conn, "autonomy_paused", "0")
    assert (await gate.run(Action("self.reminder"))).status == "ran"
    set_state(conn, "halt", "1")
    assert (await gate.run(Action("read.web"))).status == "halted"
    assert gate.ran == ["self.reminder"]


async def test_unknown_kind_is_unavailable(gate):
    assert (await gate.run(Action("read.calendar"))).status == "unavailable"


def test_always_ask_for_a_group_drops_earlier_lower_rules_under_it(tmp_path):
    p = tmp_path / "autonomy.yaml"
    save_rule(p, "act.delete", 2, "just delete")
    save_rule(p, "act.open", 3, "ask before opening")
    save_rule(p, "organise.newsletter", 1, "newsletters")
    save_rule(p, "act.*", 3, "always ask about the laptop")
    assert load_rules(p) == {"act.open": 3, "organise.newsletter": 1, "act.*": 3}


async def test_an_action_cut_off_half_way_is_still_in_the_audit_log(gate, conn):
    started = asyncio.Event()

    async def hangs(a):
        started.set()
        await asyncio.Event().wait()

    async def breaks(a):
        raise RuntimeError("hands went away")

    gate.register("act.shell", hangs)
    gate.register("act.file", breaks)
    gate.register("text.anyone", breaks)
    task = asyncio.create_task(gate.run(Action("act.shell")))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(RuntimeError):
        await gate.run(Action("act.file"))
    n = (await gate.run(Action("text.anyone"))).approval
    with pytest.raises(RuntimeError):
        await gate.approve(n)
    rows = conn.execute("SELECT kind, decision FROM audit ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [
        ("act.shell", "cut off"),
        ("act.file", "cut off"),
        ("text.anyone", "needs_approval"),
        ("text.anyone", "cut off"),
    ]
    assert conn.execute("SELECT decision FROM approvals").fetchone()[0] == "failed"


async def test_a_reminder_that_is_already_past_is_not_asked_about(gate, conn):
    set_state(conn, "autonomy_paused", "1")
    late = datetime.now(UTC) - timedelta(minutes=4)
    out = await gate.run(Action("self.reminder", details={"due": late}))
    assert (out.status, out.text) == ("failed", "That time has already passed, so I haven't set it.")
    assert gate.waiting() == [] and gate.ran == []
