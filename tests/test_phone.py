"""The Android phone: what is read off it, what is done on it and what never is. No real phone is reached."""

import json
import threading
from xml.sax.saxutils import quoteattr

import pytest
from conftest import FakeBrain
from fakedesktop import FakeDesktop
from test_computer import Script, act, laptop, say  # noqa: F401 (laptop is a fixture)

from ahmad import computer, intents
from ahmad.assistant import Assistant
from ahmad.hands import rules
from ahmad.hands.kinds import Kinds
from ahmad.hands.phone import read
from ahmad.hands.rules import Refused

GO = threading.Event()


def node(role, text="", desc="", rid="", box="[0,0][100,50]", inner="", package="com.whatsapp", **on):
    names = (
        "clickable",
        "checkable",
        "checked",
        "enabled",
        "long-clickable",
        "password",
        "selected",
        "focused",
    )
    flags = {n: "false" for n in names} | {"enabled": "true"}
    flags |= {k.replace("_", "-"): "true" if v else "false" for k, v in on.items()}
    given = {"text": text, "resource-id": rid, "class": f"android.widget.{role}", "package": package}
    given |= {"content-desc": desc, "bounds": box, **flags}
    return f"<node {' '.join(f'{k}={quoteattr(v)}' for k, v in given.items())}>{inner}</node>"


def screen(*nodes, package="com.whatsapp"):
    whole = node("FrameLayout", box="[0,0][1440,2960]", inner="".join(nodes), package=package)
    return f"WARNING: linker\n<?xml version='1.0' encoding='UTF-8' ?><hierarchy>{whole}</hierarchy>"


CHAT = screen(
    node("TextView", "Sam"),
    node(
        "LinearLayout",
        clickable=True,
        box="[0,100][1440,300]",
        inner=node("TextView", "Photos") + node("TextView", "12 new"),
    ),
    node("EditText", "hello there", rid="com.whatsapp:id/entry", clickable=True, box="[0,2000][1200,2100]"),
    node(
        "ImageButton", desc="Send", rid="com.whatsapp:id/send", clickable=True, box="[1200,2000][1440,2100]"
    ),
    node("Switch", desc="Mute", clickable=True, checkable=True, checked=True),
    node("EditText", "hunter2", rid="x:id/pin", clickable=True, password=True),
    node("Button", "Greyed out", clickable=True, enabled=False),
)


@pytest.fixture
def phone():
    d = FakeDesktop()
    d.phone_screens = [CHAT]
    return d, Kinds(d)


def see(k, **args):
    return k.identify("see.phone", args).run(GO)


def do(k, **args):
    return k.identify("act.phone", args).run(GO)


def sent(d):
    return [x[1][-1] for x in d.log if "uiautomator" not in x[1][-1] and "query-activities" not in x[1][-1]]


def test_the_screen_is_read_as_text(phone):
    _, k = phone
    assert see(k).splitlines() == [
        "Phone, app com.whatsapp:",
        "  Sam",
        "p1 LinearLayout 'Photos 12 new'",
        "p2 EditText '(entry)' = 'hello there'",
        "p3 ImageButton 'Send'",
        "p4 Switch 'Mute' [on]",
        "p5 EditText '(pin)' = '(password)'",
        "  Greyed out",
    ]


@pytest.mark.parametrize(
    "dump", ["", "ERROR: could not get idle state.", "<?xml version='1.0'?><hierarchy><no"]
)
def test_a_screen_that_cant_be_read_says_so(dump):
    with pytest.raises(Refused, match="couldn't read the phone's screen"):
        read(dump)


def test_a_tap_goes_to_where_the_thing_is_now(phone):
    d, k = phone
    see(k)
    d.phone_screens = [
        CHAT.replace("[1200,2000][1440,2100]", "[1200,1000][1440,1100]")
    ]  # the keyboard opened
    assert do(k, op="tap", element="p3") == "Tapped it."
    assert sent(d) == ["input tap 1320 1050"]


def test_nothing_is_tapped_once_it_is_gone(phone):
    d, k = phone
    see(k)
    d.phone_screens = [screen(node("Button", "Something else", clickable=True))]
    with pytest.raises(Refused, match="has changed"):
        do(k, op="tap", element="p3")
    assert sent(d) == []


def test_typing_replaces_what_is_there_and_cannot_leave_the_quotes(phone):
    d, k = phone
    see(k)
    do(k, op="type", element="p2", text="it\u2019s 100%sure; $(reboot)")
    [command] = sent(d)
    assert command.startswith(
        "input tap 600 2050 && sleep 0.6 && input keyevent 123 && input keyevent 67 67 "
    )
    assert command.count(" 67") == command.count(" 112") == len("hello there")
    assert command.endswith("""input text 'it'"'"'s%s100%' && input text 'sure;%s$(reboot)'""")


@pytest.mark.parametrize("text", ["caf\u00e9", "\U0001f600", 7, "x" * 1001])
def test_what_it_cannot_type_is_refused(phone, text):
    _, k = phone
    see(k)
    with pytest.raises(Refused):
        do(k, op="type", element="p2", text=text)


@pytest.mark.parametrize(
    ("args", "command"),
    [
        ({"op": "press", "key": "back"}, "input keyevent 4"),
        ({"op": "scroll", "direction": "down"}, "input swipe 720 1628 720 444 300"),
        ({"op": "open", "target": "com.whatsapp"}, "am start -n com.whatsapp/.Main"),
        (
            {"op": "open", "target": "https://x.com/?a=1&b=2;reboot"},
            "am start -a android.intent.action.VIEW -d 'https://x.com/?a=1&b=2;reboot'",
        ),
        ({"op": "shell", "command": "dumpsys battery"}, "dumpsys battery"),
        ({"op": "hold", "element": "p9"}, None),
        ({"op": "tap", "element": ["p1"]}, None),
        ({"op": "open", "target": "com.not.there"}, None),
        ({"op": "open", "target": "intent:#Intent;end"}, None),
        ({"op": "fly"}, None),
        ({"op": "shell", "command": "input tap 5 5"}, None),
        ({"op": "shell", "command": "am broadcast -a android.intent.action.MASTER_CLEAR"}, None),
        ({"op": "shell", "command": "rm -rf /sdcard/*"}, None),
        ({"op": "shell", "command": "cd / && rm -r '/storage/emulated/0' ; ls"}, None),
        *(
            ({"op": "shell", "command": c}, None)
            for c in (
                "reboot recovery",
                "cat /sdcard/Download/bitwarden_export.json",
                "rm",
                "rm -rf /",
                "rm -rf /sdcard",
                "rm -rf /sdcard/*/",
                "rm -rf /sdcard//*/*",
                "rm -rf /sdcard/./*",
                "rm -rf /sdcard/?*",
                "rm -rf /sdcard/[a-z]*",
                "rm -rf /sdcard/a*",
                "rm -rf /sdcard/.*",
                "rm -rf /sdcard/Download/../*",
                "rm -rf /mnt/sdcard /sdcard/a.txt",
                "rm -rf /storage/emulated/0/*",
                "rm -rf /data/media/0",
                "rm -rf /sdc*/*",
                "rm -rf /sdcar?/*",
                "rm -rf /sdcard*",
                "rm -rf /storage/emu*/0/*",
                "rm -rf /storage/emulated/0",
                "rm -rf /storage/self/prim*",
                "rm -rf /storage/1A2B-3C4D/",
                "rm -rf /data/med*/0/Download",
                "rm -rf /mnt/user/0/primary",
                "rm -rf /data/app/some.app",
                "rm -rf /sdcard/*o*a*",
                "rm -rf $EXTERNAL_STORAGE",
                "rm -rf sdcard",
                "'rm' -rf /sdcard/*",
                "r\\m -rf /sdcard/*",
                "/system/bin/rm -rf /sdcard/*",
                "rm -rf /sdcard/* # find",
                "cd /sdcard && rm -rf *",
                "find /sdcard -type f -delete",
                "find /sdcard -type f -print0 | xargs -0 rm -f",
                "find /sdcard -type f -exec sh -c 'rm \"$1\"' _ {} \\;",
                "for f in /sdcard/*; do rm -rf $f; done",
                "ls /sdcard | xargs rm -rf",
            )
        ),
        *(
            ({"op": "shell", "command": c}, c)
            for c in (
                "rm /sdcard/a.txt",
                "rm -rf /sdcard/Download/*",
                "rm -f '/sdcard/DCIM/my photo.jpg' /sdcard/b.txt",
                "rm /sdcard/DCIM/my\\ photo.jpg",
                "rm /sdcard/*.tmp",
                "rm -rf /storage/emulated/0/Download/old/",
                "rm -rf /storage/1A2B-3C4D/DCIM/*",
                "rm -rf /data/local/tmp/a.xml",
                "find /sdcard -type f | head; ls /sdcard/Recovery",
                "settings delete global some_setting",
                "pm list packages --user 0 | grep alarm",
            )
        ),
        ({"op": "open", "target": "proton.android.pass"}, None),
        ({"op": "get", "path": "/sdcard/Download/bitwarden_export.json", "to": "~/Desktop"}, None),
        ({"op": "open", "target": "com.x8bit.bitwarden"}, None),
        ({"op": "get", "path": "/sdcard/../data", "to": "~/Desktop"}, None),
    ],
)
def test_what_is_asked_of_the_phone(phone, args, command):
    d, k = phone
    see(k)
    if command is None:
        with pytest.raises(Refused):
            do(k, **args)
        assert sent(d) == []
    else:
        do(k, **args)
        assert sent(d)[-1].endswith(command)


@pytest.mark.parametrize(
    ("name", "place", "expected"),
    [
        ("Send", "com.whatsapp Sam", "change"),  # the owner lets him send from this phone
        ("Post", "com.instagram.android", "change"),
        ("Pay now", "com.shopee.sg", "spend"),
        ("S$3.98", "com.android.vending", "spend"),
        ("Next", "com.dbs.sg.dbsmbanking Home", "spend"),
        ("Next", "com.shopee.sg Checkout", "spend"),
        ("Confirm", "sg.com.hsbc.hsbcsingapore", "spend"),
        ("Card number", "com.android.chrome", "spend"),
        ("Install", "com.android.vending", "change"),
        ("Shirt S$12 4.8 stars", "com.shopee.sg", "change"),
        ("Display", "com.android.settings Settings", "change"),
    ],
)
def test_paying_on_the_phone_is_left_to_the_owner(name, place, expected):
    assert rules.classify("act.phone", name=name, place=place) == expected


def test_a_page_that_turned_into_a_checkout_is_not_pressed(phone):
    d, k = phone
    see(k)
    d.phone_screens = [CHAT.replace('text="Sam"', 'text="Checkout"')]
    with pytest.raises(Refused, match="for paying"):
        do(k, op="tap", element="p3")
    with pytest.raises(Refused, match="for paying"):
        do(k, op="press", key="enter")
    assert sent(d) == []


def rows(*names):
    row = lambda n: node("LinearLayout", clickable=True, inner=node("TextView", n))  # noqa: E731
    return screen(*(x for n in names for x in (row(n), node("TextView", "Delete", clickable=True))))


@pytest.mark.parametrize(
    "shown",
    [
        screen(node("LinearLayout", clickable=True, inner=node("TextView", "Mum did you pay the bill yet?"))),
        screen(node("TextView", "NFC and payment"), node("Switch", desc="NFC", clickable=True)),
        screen(node("TextView", "Payment received thanks"), node("Button", "Send", clickable=True)),
    ],
)
def test_words_about_paying_do_not_stop_an_ordinary_tap(phone, shown):
    d, k = phone
    d.phone_screens = [shown]
    see(k)
    target = k.identify("act.phone", {"op": "tap", "element": "p1"})
    assert rules.classify("act.phone", name=target.name, place=target.place) == "change"
    assert target.run(GO) == "Tapped it."


def test_enter_does_not_press_a_pay_button_in_focus(phone):
    d, k = phone
    d.phone_screens = [screen(node("Button", "Pay now", clickable=True, focused=True))]
    with pytest.raises(Refused, match="for paying"):
        do(k, op="press", key="enter")
    assert sent(d) == []


def test_a_look_alike_is_known_by_the_row_it_is_in(phone):
    d, k = phone
    d.phone_screens = [rows("Ann", "Ben")]
    see(k)
    d.phone_screens = [rows("Cat", "Ann")]  # a new message moved every row down
    with pytest.raises(Refused, match="has changed"):
        do(k, op="tap", element="p4")
    d.phone_screens = [rows("Ann", "Ben")]
    do(k, op="tap", element="p4")
    assert len(sent(d)) == 1


def test_a_button_that_counts_down_can_be_pressed(phone):
    d, k = phone
    d.phone_screens = [screen(node("Button", "Skip in 5", rid="x:id/skip", clickable=True))]
    see(k)
    d.phone_screens = [screen(node("Button", "Skip in 4", rid="x:id/skip", clickable=True))]
    assert do(k, op="tap", element="p1") == "Tapped it."


def test_a_number_that_tells_things_apart_is_no_countdown(phone):
    d, k = phone
    d.phone_screens = [screen(node("Button", "Item 1", rid="x:id/row", clickable=True))]
    see(k)
    d.phone_screens = [screen(node("Button", "Item 2", rid="x:id/row", clickable=True))]
    with pytest.raises(Refused, match="has changed"):
        do(k, op="tap", element="p1")


def test_a_price_button_with_a_name_of_its_own_is_left_to_the_owner(phone):
    d, k = phone
    d.phone_screens = [screen(node("Button", "S$3.98", rid="x:id/price_button", clickable=True))]
    see(k)
    target = k.identify("act.phone", {"op": "tap", "element": "p1"})
    assert rules.classify("act.phone", name=target.name, place=target.place) == "spend"


def test_a_password_is_never_given_out(phone):
    d, k = phone
    inner = node("TextView", "hunter2", password=True)
    field = node("EditText", "hunter2", clickable=True, password=True)
    d.phone_screens = [screen(node("LinearLayout", clickable=True, inner=inner), field)]
    assert "hunter2" not in see(k) and "hunter2" not in see(k, raw=True)


def test_a_field_with_too_much_in_it_is_left_as_it_is(phone):
    d, k = phone
    d.phone_screens = [screen(node("EditText", "x" * 1001, clickable=True))]
    see(k)
    with pytest.raises(Refused, match="too much text"):
        do(k, op="type", element="p1", text="hi")
    assert sent(d) == []


def test_a_long_chat_keeps_its_end_and_the_send_button(phone):
    d, k = phone
    long = node("TextView", "word " * 80 + "THE END", long_clickable=True)
    d.phone_screens = [screen(*[long] * 20, node("Button", "Send", clickable=True))]
    seen = see(k)
    assert "THE END" in seen and seen.endswith("Button 'Send'")


def test_a_moving_screen_can_still_be_scrolled(phone):
    d, k = phone
    d.phone_screens = ["ERROR: could not get idle state."]
    assert do(k, op="scroll", direction="down") == "Scrolled down."


def test_a_password_manager_on_the_phone_is_not_read(phone):
    d, k = phone
    d.phone_screens = [
        screen(node("Button", "Vault", clickable=True, package="com.x8bit.bitwarden"), package="x")
    ]
    with pytest.raises(Refused, match="password manager"):
        see(k)


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        ((1, "adb.exe: no devices/emulators found"), "plugged in"),
        ((1, "adb.exe: device unauthorized."), "Tap allow"),
        ((1, "adb.exe: more than one device/emulator"), "two phones"),
        ((None, ""), "too long"),
    ],
)
def test_a_phone_that_cant_be_reached_says_why(phone, answer, why):
    d, k = phone
    d.phone_error = answer
    with pytest.raises(Refused, match=why):
        see(k)


def test_a_file_is_copied_both_ways(phone, tmp_path):
    d, k = phone
    (tmp_path / "a.txt").write_text("x")
    assert "/sdcard/Download/a.txt" in do(k, op="put", path=str(tmp_path / "a.txt"))
    assert d.log[-1][1] == ["adb", "-d", "push", str(tmp_path / "a.txt"), "/sdcard/Download/a.txt"]
    run = d.run
    d.run = lambda argv, *a, **kw: (
        (open(argv[-1], "w").close() if "pull" in argv else None),
        run(argv, *a, **kw),
    )[1]
    do(k, op="get", path="/sdcard/DCIM/b.jpg", to=str(tmp_path))
    assert (tmp_path / "b.jpg").exists()


@pytest.mark.parametrize("argv", [["adb", "shell", "ls"], ["powershell", "-Command", "& adb.exe reboot"]])
def test_adb_is_not_run_as_a_program(phone, argv):
    with pytest.raises(Refused, match="act.phone"):
        phone[1].identify("act.shell", {"argv": argv})


# ---- through core -----------------------------------------------------------------------------------------


@pytest.fixture
def brains(monkeypatch):
    monkeypatch.setattr(computer, "PHONE_SETTLE", 0)
    return {
        "claude": Script(),
        "nim": Script(),
        "haiku": FakeBrain("no"),
        "nim_planner": FakeBrain(fail=True),
    }


async def test_a_message_is_sent_and_the_screen_looked_at_after(settings, conn, brains, laptop):  # noqa: F811
    d, _ = laptop
    d.phone_screens = [CHAT]
    brains["claude"] = Script(
        act("see.phone"),
        act("act.phone", op="tap", element="p3") + "\n" + act("act.phone", op="press", key="home"),
        json.dumps({"say": "Sent it to Sam.", "worked": True}),
    )
    a = Assistant(settings, conn, brains)
    assert (await say(a, "send that to Sam on my android"))[-1] == "Sent it to Sam."
    assert sent(d) == ["input tap 1320 2050"]  # the second step waits for a look at the first
    assert "The phone now:" in brains["claude"].seen[-1][-1]["content"]


async def test_paying_ends_the_job(settings, conn, brains, laptop):  # noqa: F811
    d, _ = laptop
    d.phone_screens = [screen(node("Button", "Pay now", clickable=True))]
    brains["claude"] = Script(act("see.phone"), act("act.phone", op="tap", element="p1"))
    [*_, line] = await say(Assistant(settings, conn, brains), "order it on my android")
    assert "Pay now" in line and "left that one to you" in line and sent(d) == []


async def test_a_phone_put_to_sleep_is_left_asleep(settings, conn, brains, laptop):  # noqa: F811
    d, _ = laptop
    brains["claude"] = Script(
        act("act.phone", op="press", key="sleep"), json.dumps({"say": "It's off.", "worked": True})
    )
    assert (await say(Assistant(settings, conn, brains), "turn the screen off on my android"))[
        -1
    ] == "It's off."
    assert [x[1][-1] for x in d.log] == ["input keyevent 223"]


async def test_a_look_that_failed_is_made_up_for_by_the_next(settings, conn, brains, laptop):  # noqa: F811
    d, _ = laptop
    d.phone_screens = ["moving", CHAT]
    brains["claude"] = Script(
        act("act.phone", op="press", key="home"),
        act("see.phone"),
        json.dumps({"say": "You're home.", "worked": True}),
    )
    assert (await say(Assistant(settings, conn, brains), "go home on my android"))[-1] == "You're home."
    assert sum("uiautomator" in x[1][-1] for x in d.log) == 2


async def test_sleep_after_a_look_that_failed_does_not_wake_it(settings, conn, brains, laptop):  # noqa: F811
    d, _ = laptop
    d.phone_screens = ["moving"]
    brains["claude"] = Script(
        act("act.phone", op="press", key="home"),
        act("act.phone", op="press", key="sleep"),
        json.dumps({"say": "It's off.", "worked": True}),
    )
    [*_, line] = await say(Assistant(settings, conn, brains), "home then sleep on my android")
    assert d.log[-1][1][-1] == "input keyevent 223" and "check it" in line


async def test_open_on_the_phone_is_not_opened_on_the_laptop(settings, conn, brains, laptop):  # noqa: F811
    d, _ = laptop
    d.known["whatsapp on my phone"] = ("C:/x.exe", "x")
    await say(Assistant(settings, conn, brains), "open whatsapp on my phone")
    assert ("open", "C:/x.exe") not in d.log


def test_the_android_needs_no_judge():
    assert intents.is_computer("what's on my android") and intents.is_computer("turn wifi off on the samsung")
    assert not intents.is_computer("my mum is on the phone")
