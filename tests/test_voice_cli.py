"""The parts of `ahmad-voice` that need no voice extra."""

import os
import sys

from ahmad.voice import cli


def test_voice_env_fills_in_only_what_is_not_set(tmp_path, monkeypatch):
    monkeypatch.setenv("AHMAD_VOICE", "from-the-environment")
    monkeypatch.delenv("AHMAD_END_SILENCE", raising=False)
    settings = tmp_path / "voice.env"
    settings.write_bytes(b"\xef\xbb\xbf# comment\r\nAHMAD_VOICE=from-the-file\r\nAHMAD_END_SILENCE=0.6\r\n")
    cli.load_settings(settings)
    assert os.environ["AHMAD_VOICE"] == "from-the-environment"
    assert os.environ.pop("AHMAD_END_SILENCE") == "0.6"
    cli.load_settings(tmp_path / "missing.env")  # no file, nothing to do


def test_without_a_console_output_goes_to_the_log(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "APP_DIR", tmp_path / "Ahmad")
    monkeypatch.setattr(cli, "SETTINGS", tmp_path / "voice.env")
    monkeypatch.setattr(sys, "stdout", None)  # what ahmad-voicew starts with
    monkeypatch.setattr(sys, "stderr", None)
    cli.main()
    print("ready", file=sys.stderr)
    log = sys.stderr
    monkeypatch.undo()
    log.close()
    assert (tmp_path / "Ahmad" / "voice.log").read_text(encoding="utf-8") == "ready\n"
