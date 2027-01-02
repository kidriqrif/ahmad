"""Step 3 tests: recordings for agents, Gmail reply drafts, and Claude Code chats for agent-coach."""

from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from ahmad import agents, assistant, texting
from ahmad.core import chats, noteproc
from ahmad.mail import Mail
from ahmad.policy import Action

# ---- recordings --------------------------------------------------------------------------------------------


async def test_audio_file_without_models_returns_clear_error(settings, tmp_path):
    desk = agents.Desk(settings)
    desk.prepare()
    studio = agents.BY_NAME["content-studio"]
    (desk.folder(studio) / "memo.mp3").write_bytes(b"fake-audio")
    with pytest.raises(agents.Unusable, match="speech transcription isn't set up"):
        await desk.files(studio)


async def test_audio_file_transcribes_and_hides_keys(settings, monkeypatch):
    desk = agents.Desk(settings)
    desk.prepare()
    studio = agents.BY_NAME["content-studio"]
    (desk.folder(studio) / "memo.mp3").write_bytes(b"fake-audio")
    fake_secret = "sk-ant-api03-" + "a" * 40
    mock = AsyncMock(return_value={"text": f"Hello world my key is {fake_secret}", "seconds": 12})
    monkeypatch.setattr(agents, "_transcribe_apart", mock)
    found, looks = await desk.files(studio, models_dir=settings.models_dir)
    assert looks == []
    assert "memo (transcript).txt" in found
    transcript = found["memo (transcript).txt"]
    assert "Hello world" in transcript
    assert fake_secret not in transcript
    mock.assert_awaited_once()


async def test_audio_error_reasons_are_human_friendly(settings, monkeypatch):
    desk = agents.Desk(settings)
    desk.prepare()
    studio = agents.BY_NAME["content-studio"]
    (desk.folder(studio) / "memo.wav").write_bytes(b"fake")
    for err, expected in (
        ("setup", "speech models aren't set up"),
        ("long", "over 30 minutes"),
        ("bad", "readable audio file"),
        ("timeout", "took too long"),
    ):
        monkeypatch.setattr(agents, "_transcribe_apart", AsyncMock(return_value={"error": err}))
        with pytest.raises(agents.Unusable, match=expected):
            await desk.files(studio, models_dir=settings.models_dir)


def test_noteproc_recording_rejects_missing_and_oversized(tmp_path):
    assert noteproc.transcribe_recording(tmp_path, tmp_path / "missing.mp3") == {"error": "missing"}
    big = tmp_path / "big.mp3"
    big.write_bytes(b"x")
    # Patch limit down instead of allocating 21 MB in test.
    old = noteproc.MAX_RECORDING_BYTES
    try:
        noteproc.MAX_RECORDING_BYTES = 0
        assert noteproc.transcribe_recording(tmp_path, big) == {"error": "long"}
    finally:
        noteproc.MAX_RECORDING_BYTES = old


async def test_telegram_accepts_audio_and_jsonl_messages(settings, conn, monkeypatch):
    settings.telegram_owner_chat_id = "12345"
    a = assistant.Assistant(settings, conn)
    t = texting.Texting(settings, conn, a, lambda _: None, lambda _: "")
    got_files = []

    async def fake_dl(file_id, most=0):
        got_files.append(file_id)
        return b"audio-bytes"

    monkeypatch.setattr(t, "_download", fake_dl)
    out = await t._fetch_files(
        [
            {"message_id": 7, "audio": {"file_id": "a1", "file_size": 100}},
            {"message_id": 8, "document": {"file_id": "j1", "file_name": "chat.jsonl", "file_size": 50}},
        ]
    )
    assert [name for name, _ in out] == ["recording 7.mp3", "chat.jsonl"]
    assert got_files == ["a1", "j1"]


# ---- Gmail drafts ------------------------------------------------------------------------------------------


def test_extract_drafts_validates_cleans_and_caps_at_five():
    fake_secret = "sk-ant-api03-" + "b" * 40
    blocks = []
    for i in range(6):
        blocks.append(
            f"{agents.DRAFT_OPEN}\nTo: person{i}@example.com\nSubject: Re: Topic {i}\n\n"
            f"Reply {i} with {fake_secret}\n{agents.DRAFT_CLOSE}"
        )
    bad_blocks = [
        f"{agents.DRAFT_OPEN}\nTo: noreply@example.com\nSubject: Re: Bot\n\nHi\n{agents.DRAFT_CLOSE}",
        (
            f"{agents.DRAFT_OPEN}\nTo: a@example.com, b@example.com\n"
            f"Subject: Re: Multi\n\nHi\n{agents.DRAFT_CLOSE}"
        ),
        f"{agents.DRAFT_OPEN}\nTo: not-an-email\nSubject: Re: Bad\n\nHi\n{agents.DRAFT_CLOSE}",
        f"{agents.DRAFT_OPEN}\nTo: ok@example.com\nSubject: Re: Empty\n\n\n{agents.DRAFT_CLOSE}",
    ]
    piece = "# Summary\n\n" + "\n\n".join(blocks + bad_blocks)
    cleaned, drafts = agents.extract_drafts(piece)
    assert agents.DRAFT_OPEN not in cleaned and agents.DRAFT_CLOSE not in cleaned
    assert len(drafts) == agents.MAX_DRAFTS
    assert [d["to"] for d in drafts] == [f"person{i}@example.com" for i in range(5)]
    assert all(fake_secret not in d["body"] for d in drafts)
    assert "**Draft reply (To: person0@example.com" in cleaned


class FakeDraftImap:
    def __init__(self):
        self.appended = []

    def __call__(self, host, port, ssl_context=None, timeout=None):
        return self

    def login(self, user, password):
        return "OK", []

    def logout(self):
        return "BYE", []

    def list(self):
        return "OK", [b'(\\HasNoChildren \\Drafts) "/" "[Gmail]/Drafts"']

    def append(self, folder, flags, date_time, message):
        self.appended.append((folder, flags, message))
        return "OK", [b"[APPENDUID 1 1]"]


async def test_agent_saves_drafts_through_gate_and_respects_ask_rule(settings, conn, monkeypatch):
    settings.gmail_address = "owner@example.com"
    settings.gmail_app_password = SecretStr("abcd efgh ijkl mnop")
    fake_imap = FakeDraftImap()
    a = assistant.Assistant(settings, conn)
    monkeypatch.setattr(a.skills, "mailbox", lambda: Mail("owner@example.com", "pw", connect=fake_imap))

    draft_reply = (
        f"I wrote one draft.\n=== DRAFT ===\n# Brief\n\n"
        f"{agents.DRAFT_OPEN}\nTo: alice@example.com\nSubject: Re: Friday\n\n"
        f"Yes, Friday works.\n{agents.DRAFT_CLOSE}"
    )

    async def fake_ask(agent, system, msgs, looks):
        if "You check a piece" in system:
            return "PASS", "claude"
        assert agents.DRAFT_OPEN in system
        return draft_reply, "claude"

    monkeypatch.setattr(a, "_ask_agent", fake_ask)
    chief = agents.BY_NAME["chief-of-staff"]
    # Provide mail material without touching Gmail.
    a.skills.for_agents[("chief-of-staff", "read.email")] = (float("inf"), "From: Alice <alice@example.com>")
    a.skills.for_agents[("chief-of-staff", "read.calendar")] = (float("inf"), "Today: open")
    reply, piece, _ = await a._work_alone(chief, "brief me", [], False, None)
    assert "Saved 1 unsent reply draft in Gmail." in reply
    assert len(fake_imap.appended) == 1
    assert b"alice@example.com" in fake_imap.appended[0][2]
    assert agents.DRAFT_OPEN not in piece

    # Audit holds target "agents" and never leaks the recipient address or subject.
    rows = conn.execute("SELECT kind, detail FROM audit WHERE kind = 'draft'").fetchall()
    assert rows and all(json.loads(r["detail"]).get("target") == "agents" for r in rows)
    audit_dump = " ".join(str(tuple(r)) for r in conn.execute("SELECT * FROM audit").fetchall())
    assert "alice@example.com" not in audit_dump and "Friday" not in audit_dump

    # With "always ask me about drafts", the piece is saved and drafts wait for approval.
    fake_imap.appended.clear()
    (settings.ahmad_home / "autonomy.yaml").write_text(
        "rules:\n  - said: always ask about drafts\n    kind: draft\n    level: 3\n",
        encoding="utf-8",
    )
    a.skills.for_agents[("chief-of-staff", "read.email")] = (float("inf"), "From: Alice <alice@example.com>")
    a.skills.for_agents[("chief-of-staff", "read.calendar")] = (float("inf"), "Today: open")
    reply2, _, _ = await a._work_alone(chief, "brief me", [], False, None)
    assert "wait for your yes before going into Gmail" in reply2
    assert fake_imap.appended == []
    assert len(a.gate.waiting()) == 1
    aid = a.gate.waiting()[0]
    row = conn.execute("SELECT action FROM approvals WHERE id = ?", (aid,)).fetchone()
    assert "alice" not in json.loads(row["action"])["summary"].lower()


async def test_save_agent_drafts_skips_when_gmail_not_set_and_redacts_keys(settings, conn, monkeypatch):
    a = assistant.Assistant(settings, conn)
    chief = agents.BY_NAME["chief-of-staff"]
    assert await a._save_drafts(chief, [{"to": "a@example.com", "subject": "Hi", "body": "Body"}]) == ""

    settings.gmail_address = "owner@example.com"
    settings.gmail_app_password = SecretStr("abcd efgh ijkl mnop")
    fake_imap = FakeDraftImap()
    monkeypatch.setattr(a.skills, "mailbox", lambda: Mail("owner@example.com", "pw", connect=fake_imap))
    secret = "sk-ant-api03-" + "c" * 40
    msg = await a.skills.save_agent_drafts(
        Action(
            "draft",
            target="agents",
            details={
                "agent": "chief-of-staff",
                "drafts": [{"to": "a@example.com", "subject": "S", "body": f"x {secret}"}],
            },
        )
    )
    assert "Saved 1 unsent reply draft in Gmail." in msg
    assert secret.encode() not in fake_imap.appended[0][2]


# ---- Claude Code chats for agent-coach ---------------------------------------------------------------------


def _jsonl_lines(items):
    return "\n".join(json.dumps(x) for x in items)


def test_chats_parse_session_filters_noise_and_hides_keys():
    secret = "sk-ant-api03-" + "d" * 40
    raw = _jsonl_lines(
        [
            {"type": "custom-title", "title": "My refactor"},
            {"type": "api-request", "message": {"role": "user", "content": "skip me"}},
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": "injected skill"}},
            {
                "type": "user",
                "timestamp": "2027-01-01T10:00:00Z",
                "message": {
                    "role": "user",
                    "content": f"No, keep it short <system-reminder>hid</system-reminder> {secret}",
                },
            },
            {
                "type": "user",
                "message": {"role": "user", "content": [{"type": "tool_result", "content": "huge dump"}]},
            },
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "secret thought"},
                        {"type": "tool_use", "name": "bash"},
                        {"type": "text", "text": "Got it, shorter reply."},
                    ],
                },
            },
        ]
    )
    out = chats.parse_session(raw)
    assert "### My refactor" in out
    assert "No, keep it short" in out
    assert "Got it, shorter reply." in out
    for hidden in ("skip me", "injected skill", "system-reminder", "huge dump", "secret thought", secret):
        assert hidden not in out


def test_chats_export_projects_newest_first(tmp_path):
    proj = tmp_path / "proj" / "my-app"
    proj.mkdir(parents=True)
    old = proj / "old.jsonl"
    new = proj / "new.jsonl"
    old.write_text(
        _jsonl_lines([{"type": "user", "message": {"role": "user", "content": "older chat"}}]), "utf-8"
    )
    new.write_text(
        _jsonl_lines([{"type": "user", "message": {"role": "user", "content": "newer chat"}}]), "utf-8"
    )
    old_mtime = datetime(2026, 12, 1).timestamp()
    new_mtime = datetime(2027, 1, 1).timestamp()
    import os

    os.utime(old, (old_mtime, old_mtime))
    os.utime(new, (new_mtime, new_mtime))
    dest = tmp_path / "out" / chats.EXPORT_NAME
    count, chars = chats.export_projects(tmp_path / "proj", dest, max_sessions=1)
    assert count == 1 and chars > 0
    content = dest.read_text("utf-8")
    assert "newer chat" in content and "older chat" not in content


async def test_jsonl_only_accepted_for_agent_coach_and_synced_chats_loaded(settings, conn):
    desk = agents.Desk(settings)
    desk.prepare()
    coach = agents.BY_NAME["agent-coach"]
    contract = agents.BY_NAME["contract-reader"]
    raw = _jsonl_lines([{"type": "user", "message": {"role": "user", "content": "please redo that"}}])
    sent_coach = desk.take(coach, [("s.jsonl", raw.encode("utf-8"))])
    found, _ = await desk.files(coach, sent_coach)
    assert "s (chat).md" in found and "please redo that" in found["s (chat).md"]

    sent_contract = desk.take(contract, [("s.jsonl", raw.encode("utf-8"))])
    # contract-reader ignores .jsonl in Desk.files (not in KINDS), and _open refuses it directly too.
    with pytest.raises(agents.Unusable, match="only for my agent coach"):
        await agents._open(sent_contract / "s.jsonl", agent_name="contract-reader")

    a = assistant.Assistant(settings, conn)
    mat_none = await a._agent_material(coach, {}, [], "review", [])
    assert "none synced yet" in mat_none

    sync_path = desk.folder(coach) / "chats" / chats.EXPORT_NAME
    sync_path.parent.mkdir(parents=True, exist_ok=True)
    sync_path.write_text("### Demo\n\n**Owner:** redo that please", "utf-8")
    mat_some = await a._agent_material(coach, {}, [], "review", [])
    assert "Synced Claude Code chats" in mat_some and "redo that please" in mat_some
    assert desk.chats(contract) == ("", None)
