"""The messages between core and the call child, and the limits of a call. No process, no network."""

import json
import subprocess
import sys

import pytest

from ahmad import server
from ahmad.core import callproc, calltext, ringer
from ahmad.core import callproto as cp

EVENTS = [
    {"event": "ready", "v": 1},
    {"event": "ringing"},
    {"event": "incoming"},
    {"event": "connected"},
    {"event": "spoke", "key": "alert_urgent"},
    {"event": "heard", "text": "no", "seconds": 1.4},
    {"event": "heard", "text": "", "seconds": 0},
    {"event": "silence"},
    {"event": "refused", "what": "say"},
    {"event": "ended", "reason": "owner_hung_up", "seconds": 61.2},
    {"event": "ended", "reason": "no_answer", "seconds": 0},
]
MARKER = "zq-marker-never-in-an-error"


def line(msg) -> bytes:
    return json.dumps(msg).encode() + b"\n"


# --- events ---


@pytest.mark.parametrize("event", EVENTS, ids=lambda e: f"{e['event']}-{len(e)}")
def test_roundtrip_every_event(event):
    wire = cp.encode(event)
    assert wire.endswith(b"\n") and wire.count(b"\n") == 1
    assert cp.decode_event(wire) == event


def test_every_event_name_and_every_child_reason_is_covered_by_the_roundtrip():
    assert {e["event"] for e in EVENTS} == set(cp._EVENTS)
    for reason in cp.CHILD_REASONS:
        event = {"event": "ended", "reason": reason, "seconds": 3}
        assert cp.decode_event(cp.encode(event)) == event


def test_encode_is_compact_utf8_with_one_lf():
    wire = cp.encode({"event": "heard", "text": "caf\u00e9 \U0001f600", "seconds": 1})
    assert wire == '{"event":"heard","text":"caf\u00e9 \U0001f600","seconds":1}\n'.encode()


def test_encode_refuses_a_line_over_the_limit():
    def heard(n):
        return {"event": "heard", "text": "a" * n, "seconds": 1}

    room = cp.MAX_LINE_BYTES - len(cp.encode(heard(0)))
    assert len(cp.encode(heard(room))) == cp.MAX_LINE_BYTES  # the LF counts, and exactly the limit fits
    with pytest.raises(ValueError, match="MAX_LINE_BYTES"):
        cp.encode(heard(room + 1))
    with pytest.raises(ValueError, match="MAX_LINE_BYTES"):
        cp.encode({"say": "x" * 5000})


def test_encode_refuses_nan_and_infinity():
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValueError):
            cp.encode({"event": "heard", "text": "", "seconds": bad})


def test_the_longest_transcript_of_four_byte_characters_still_fits():
    event = {"event": "heard", "text": "\U0001f600" * cp.MAX_HEARD_CHARS, "seconds": 20}
    assert len(cp.encode(event)) < cp.MAX_LINE_BYTES  # escaped as \uXXXX pairs it would be about 6000 bytes
    assert cp.decode_event(cp.encode(event)) == event


def test_decode_cuts_a_long_transcript_instead_of_refusing_it():
    got = cp.decode_event(line({"event": "heard", "text": "ab" * 400, "seconds": 2}))
    assert got["text"] == ("ab" * 400)[: cp.MAX_HEARD_CHARS] and len(got["text"]) == cp.MAX_HEARD_CHARS


BAD_EVENTS = {
    "unknown event": {"event": "answered"},
    "no event": {"v": 1},
    "event is not text": {"event": 7},
    "event is a list": {"event": ["ready"]},
    "event is a command": {"say": "goodbye", "listen": False},
    "ready without v": {"event": "ready"},
    "ready with another version": {"event": "ready", "v": 2},
    "ready with v true": {"event": "ready", "v": True},
    "ready with v as text": {"event": "ready", "v": "1"},
    "spoke without key": {"event": "spoke"},
    "spoke with a number key": {"event": "spoke", "key": 3},
    "heard without text": {"event": "heard", "seconds": 1},
    "heard without seconds": {"event": "heard", "text": "no"},
    "heard text is a number": {"event": "heard", "text": 5, "seconds": 1},
    "heard seconds is text": {"event": "heard", "text": "no", "seconds": "1"},
    "heard seconds is true": {"event": "heard", "text": "no", "seconds": True},
    "heard seconds is negative": {"event": "heard", "text": "no", "seconds": -0.1},
    "refused for another thing": {"event": "refused", "what": "hangup"},
    "refused without what": {"event": "refused"},
    "ended without reason": {"event": "ended", "seconds": 1},
    "ended without seconds": {"event": "ended", "reason": "busy"},
    "ended with an unknown reason": {"event": "ended", "reason": "exploded", "seconds": 1},
    "ended reason is a list": {"event": "ended", "reason": ["busy"], "seconds": 1},
    "ended reason is a number": {"event": "ended", "reason": 3, "seconds": 1},
    "ended seconds is null": {"event": "ended", "reason": "busy", "seconds": None},
    # codes that only core assigns: the child must never claim them
    **{
        f"ended with the core code {r}": {"event": "ended", "reason": r, "seconds": 1}
        for r in sorted(cp.CORE_REASONS)
    },
}


@pytest.mark.parametrize("msg", BAD_EVENTS.values(), ids=BAD_EVENTS.keys())
def test_decode_refuses_unknown_event_and_unknown_reason(msg):
    with pytest.raises(cp.ProtocolError):
        cp.decode_event(line(msg))


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\n",
        b"not json\n",
        b"[]\n",
        b"3\n",
        b'"ready"\n',
        b"null\n",
        b'{"event": "ready", "v": 1}{"x":1}\n',  # two objects on a line
        b'{"event": "ready", "v": 1\n',  # cut short
        b'{"event": "heard", "text": "no", "seconds": NaN}\n',
        b'{"event": "heard", "text": "no", "seconds": Infinity}\n',
        b'{"event": "heard", "text": "no", "seconds": 1e999}\n',
        b'{"event": "spoke", "key": "\xff\xfe"}\n',  # not UTF-8
        b"[" * 4000 + b"\n",  # nesting deep enough to overflow the parser's stack
        b"x" * (cp.MAX_LINE_BYTES + 1),
    ],
    ids=lambda raw: repr(raw[:24]),
)
def test_decode_refuses_a_line_that_is_not_one_valid_message(raw):
    with pytest.raises(cp.ProtocolError):
        cp.decode_event(raw)
    with pytest.raises(cp.ProtocolError):
        cp.decode_command(raw)


def test_decode_refuses_text_that_is_not_bytes():
    for bad in ('{"event":"ringing"}', None, 5):
        with pytest.raises(cp.ProtocolError):
            cp.decode_event(bad)


def test_decode_ignores_unknown_fields():
    crowded = {"event": "heard", "text": "no", "seconds": 1, "extra": MARKER, "nested": {"a": [1]}}
    assert cp.decode_event(line(crowded)) == {"event": "heard", "text": "no", "seconds": 1}  # and drops them
    assert cp.decode_event(line({"event": "ringing", "later": True})) == {"event": "ringing"}
    assert cp.decode_command(line({"say": "goodbye", "listen": True, "later": 1})) == {
        "say": "goodbye",
        "listen": True,
    }
    assert cp.decode_command(line({"hangup": True, "listen": True, "later": 1})) == {"hangup": True}


def test_a_protocol_error_never_holds_the_line_or_its_cause():
    """A line can be a transcript: no error may quote it, and no cause may keep it (JSONDecodeError.doc)."""
    lines = [
        line({"event": "heard", "text": MARKER, "seconds": "x"}),  # a bad field next to a transcript
        line({"event": MARKER}),
        line({"event": "ended", "reason": MARKER, "seconds": 1}),
        line({"say": MARKER, "hangup": True}),
        b'{"event": "heard", "text": "' + MARKER.encode() + b'", "seconds": NaN}\n',
        b'{"event": "heard", "text": "' + MARKER.encode() + b'"\n',
        b"\xff" + MARKER.encode(),
        line({"speak": MARKER * 40}),
        line({"speak": MARKER, "say": "goodbye"}),
        MARKER.encode() * 400,
    ]
    for raw in lines:
        for decode in (cp.decode_event, cp.decode_command):
            with pytest.raises(cp.ProtocolError) as e:
                decode(raw)
            assert MARKER not in str(e.value) + repr(e.value)
            assert e.value.__cause__ is None  # and a context, if there is one, is hidden: `from None`
            assert e.value.__context__ is None or e.value.__suppress_context__


def test_protocol_error_is_a_value_error():
    assert issubclass(cp.ProtocolError, ValueError)


# --- commands ---


def test_roundtrip_commands():
    for command in (
        {"say": "alert_urgent", "listen": True},
        {"say": "goodbye", "listen": False},
        {"speak": "It's 3 p.m.\nAnything else?", "listen": True},
        {"hangup": True},
    ):
        assert cp.decode_command(cp.encode(command)) == command


def test_a_missing_listen_becomes_false():
    assert cp.decode_command(line({"say": "goodbye"})) == {"say": "goodbye", "listen": False}


def test_an_unknown_say_key_is_not_for_the_decoder_to_refuse():
    # the child looks the key up in calltext.LINES and answers an unknown one with a "refused" event, so the
    # decoder only checks that it is text
    assert cp.decode_command(line({"say": "no such key", "listen": True})) == {
        "say": "no such key",
        "listen": True,
    }


def test_speak_takes_text_up_to_the_limit():
    text = "a" * cp.MAX_SPEAK_CHARS
    assert cp.decode_command(line({"speak": text})) == {"speak": text, "listen": False}


def test_the_longest_speech_of_four_byte_characters_fits_one_line():
    command = {"speak": "\U0001f600" * cp.MAX_SPEAK_CHARS, "listen": True}
    assert cp.decode_command(cp.encode(command)) == command


def test_the_speech_key_is_not_a_fixed_line():
    assert cp.SPEECH_KEY == "speech" and cp.SPEECH_KEY not in calltext.LINES


BAD_COMMANDS = {
    "speak is empty": {"speak": ""},
    "speak is blank": {"speak": " \n\t "},
    "speak is too long": {"speak": "a" * 901},
    "speak is a number": {"speak": 3},
    "speak is null": {"speak": None},
    "speak and say": {"speak": "hi", "say": "goodbye"},
    "speak and hangup": {"speak": "hi", "hangup": True},
    "speak with listen 1": {"speak": "hi", "listen": 1},
    "neither": {"listen": True},
    "an event": {"event": "ringing"},
    "both": {"say": "goodbye", "hangup": True},
    "say is a number": {"say": 3},
    "say is null": {"say": None},
    "say is a list": {"say": ["goodbye"]},
    "listen is 1": {"say": "goodbye", "listen": 1},
    "listen is text": {"say": "goodbye", "listen": "true"},
    "listen is null": {"say": "goodbye", "listen": None},
    "hangup is false": {"hangup": False},
    "hangup is 1": {"hangup": 1},
    "hangup is text": {"hangup": "true"},
    "hangup is null": {"hangup": None},
}


@pytest.mark.parametrize("msg", BAD_COMMANDS.values(), ids=BAD_COMMANDS.keys())
def test_decode_command_refuses_a_malformed_command(msg):
    with pytest.raises(cp.ProtocolError):
        cp.decode_command(line(msg))


# --- the constants and the reason sets ---


def test_hard_limit_shorter_than_alert_interval():
    alert_every = server.ALERT_EVERY.total_seconds()
    # a child that outlives a crashed core can never overlap with the next ring, grace for the kill included
    assert cp.HARD_LIMIT_SECONDS + cp.EXIT_GRACE_SECONDS < alert_every


def test_ring_seconds_match_ringer():
    assert cp.RING_SECONDS == ringer.RING_SECONDS


def test_max_call_is_within_hard_limit_with_ring_and_ready():
    # the child's whole life: startup until "ready", the ring, the call itself, and the hang-up grace
    dial = cp.RING_SECONDS + callproc.DIAL_SLACK_SECONDS
    assert cp.READY_SECONDS + dial + cp.MAX_CALL_SECONDS + cp.EXIT_GRACE_SECONDS <= cp.HARD_LIMIT_SECONDS
    assert cp.HARD_LIMIT_SECONDS + cp.EXIT_GRACE_SECONDS + 5 < server.ALERT_EVERY.total_seconds()


def test_the_numbers_of_section_5():
    assert (cp.PROTOCOL_VERSION, cp.RING_SECONDS, cp.READY_SECONDS, cp.MAX_CALL_SECONDS) == (1, 30, 45, 420)
    assert (cp.SILENCE_SECONDS, cp.LISTEN_MAX_SECONDS, cp.SETTLE_SECONDS) == (15, 20, 0.3)
    assert (cp.HARD_LIMIT_SECONDS, cp.EXIT_GRACE_SECONDS, cp.MAX_SPEAK_CHARS) == (570, 10, 900)
    assert (cp.MAX_LINE_BYTES, cp.MAX_HEARD_CHARS) == (4096, 500)


def test_the_reason_sets_are_the_ones_of_section_4_and_10():
    assert cp.CHILD_REASONS == set(
        "owner_hung_up declined busy no_answer ring_failed not_signed_in not_configured media_failed "
        "max_time hangup_by_core models_missing audio_failed internal_error".split()
    )
    assert cp.CORE_REASONS == set(
        "child_start_failed ready_timeout child_died_early child_died hard_limit halted protocol_error "
        "silence said_bye".split()
    )
    assert cp.FALLBACK_REASONS == set(
        "child_start_failed ready_timeout child_died_early internal_error models_missing audio_failed "
        "protocol_error".split()
    )
    assert not cp.CHILD_REASONS & cp.CORE_REASONS  # a code is the child's or core's, never both
    assert cp.FALLBACK_REASONS <= cp.CHILD_REASONS | cp.CORE_REASONS
    assert isinstance(cp.CHILD_REASONS, frozenset) and isinstance(cp.FALLBACK_REASONS, frozenset)
    assert isinstance(cp.CORE_REASONS, frozenset)


def test_a_reason_that_has_rung_the_phone_never_falls_back():
    # the child only reports these after the owner's phone may have rung; none may lead to a second ring
    for reason in (
        "declined",
        "busy",
        "no_answer",
        "ring_failed",
        "media_failed",
        "child_died",
        "hard_limit",
    ):
        assert reason not in cp.FALLBACK_REASONS
    for reason in ("not_signed_in", "not_configured", "halted"):  # before ringing, but no ring would work
        assert reason not in cp.FALLBACK_REASONS


def test_the_module_imports_only_the_standard_library():
    code = (
        "import sys; before = set(sys.modules); import ahmad.core.callproto; "
        "new = {m.split('.')[0] for m in set(sys.modules) - before}; "
        "new -= set(sys.stdlib_module_names) | {'ahmad'}; "
        "assert not new, sorted(new)"
    )
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603 - fixed code, our interpreter
