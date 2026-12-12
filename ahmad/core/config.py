"""Settings, read from the process environment and from ahmad.env in the profile's .ahmad folder. The
environment wins."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from ahmad.core.importenv import env_path
from ahmad.core.pipes import CORE_PIPE, HANDS_PIPE


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", env_file=env_path(), env_file_encoding="utf-8-sig")

    # AHMAD_* paths; tests point them at temp dirs
    ahmad_home: Path = Path.home() / ".ahmad"
    ahmad_work: Path = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Ahmad" / "work"
    ahmad_pipe: str = CORE_PIPE
    # the owner's hands, which core drives. Only tests override it: hands does not read ahmad.env, so a value
    # set there would leave core calling a pipe nobody serves
    ahmad_hands_pipe: str = HANDS_PIPE
    # the only account allowed to talk to core. No default: `ops\ahmad-setup.ps1 deploy` writes it into
    # ahmad.env, and `ahmad run` refuses to start without it.
    ahmad_owner: str = ""

    ahmad_ollama_url: str = "http://127.0.0.1:11434"
    ahmad_searxng_url: str = "http://127.0.0.1:8888"
    ahmad_local_model: str = "llama3.2:3b"
    # the model that reads each request for private details, on the same Ollama server so it stays on the
    # laptop. Bigger than the chat model on purpose: the 3B one caught 5 of 20 private requests, this one 18
    # (docs/benchmarks.md). Empty means use the chat model above.
    ahmad_label_model: str = "llama3.1:8b"
    # phone alerts for urgent approvals go through a Telegram bot (free). Without a token and the owner's chat
    # id there are no alerts.
    ahmad_telegram_url: str = "https://api.telegram.org"
    ahmad_nim_url: str = "https://integrate.api.nvidia.com/v1"
    ahmad_nim_model: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    ahmad_claude_model: str = "sonnet"
    # Singapore by default (Open-Meteo)
    ahmad_lat: float = 1.29
    ahmad_lon: float = 103.85
    ahmad_place: str = "Singapore"

    # secrets: SecretStr keeps them out of repr, logs and the audit log
    nvidia_api_key: SecretStr | None = None
    # whoever holds the bot token can speak as the bot, so it is a secret too
    telegram_bot_token: SecretStr | None = None
    telegram_owner_chat_id: str = ""

    @property
    def db_path(self) -> Path:
        return self.ahmad_home / "ahmad.db"
