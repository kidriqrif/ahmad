"""Settings, read from the process environment and from ahmad.env in the profile's .ahmad folder. The
environment wins."""

from __future__ import annotations

import os
import re
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ahmad.core.importenv import env_path
from ahmad.core.pipes import CORE_PIPE, HANDS_PIPE


class Settings(BaseSettings):
    # hide_input_in_errors: a value that does not parse is never repeated in the error (it may be a secret)
    model_config = SettingsConfigDict(
        extra="ignore", env_file=env_path(), env_file_encoding="utf-8-sig", hide_input_in_errors=True
    )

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

    ahmad_searxng_url: str = "http://127.0.0.1:8888"
    # phone alerts for urgent approvals go through a Telegram bot (free). Without a token and the owner's chat
    # id there are no alerts.
    ahmad_telegram_url: str = "https://api.telegram.org"
    # the headlines he reads on "what's in the news": any free RSS feed, https only
    ahmad_news_url: str = "https://feeds.bbci.co.uk/news/world/rss.xml"
    ahmad_nim_url: str = "https://integrate.api.nvidia.com/v1"
    ahmad_nim_model: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    ahmad_claude_model: str = "sonnet"
    # the video factory's pictures: NVIDIA's free hosted image models, and Ahmad's own Kokoro voice
    ahmad_image_url: str = "https://ai.api.nvidia.com/v1/genai"
    ahmad_image_model: str = "black-forest-labs/flux.2-klein-4b"
    ahmad_voice: str = "am_michael"
    # his voice on a phone call: the one the owner picked for the laptop (AHMAD_VOICE in voice.env, which core
    # cannot read), and not the one the videos use
    ahmad_call_voice: str = "bm_george"
    # the owner's own ComfyUI, for moving pictures; used while it is running, "off" means never (comfy.py)
    ahmad_comfy_url: str = "http://127.0.0.1:8188"
    # Singapore by default (Open-Meteo)
    ahmad_lat: float = 1.29
    ahmad_lon: float = 103.85
    ahmad_place: str = "Singapore"

    # secrets: SecretStr keeps them out of repr, logs and the audit log
    nvidia_api_key: SecretStr | None = None
    # whoever holds the bot token can speak as the bot, so it is a secret too
    telegram_bot_token: SecretStr | None = None
    telegram_owner_chat_id: str = ""
    # Gmail, read over IMAP with an app password (spec/SPEC-email-drafts.md). Without both there is no email.
    gmail_address: str = ""
    gmail_app_password: SecretStr | None = None
    # the "ringer": a second Telegram account that rings the owner (see "Calling the owner" in
    # spec/SPEC-computer-control.md) and, with AHMAD_CALLS on, talks to them (spec/SPEC-calls.md). Its session
    # string is a full key to it: keep it secret.
    telegram_ringer_api_id: int = 0
    telegram_ringer_api_hash: SecretStr | None = None
    telegram_ringer_session: SecretStr | None = None
    # the access hash the ringer account holds for the owner's user; it only works for that one account
    telegram_ringer_owner_access: int = Field(0, repr=False)
    # two-way calls (spec/SPEC-calls.md): when the owner answers the ring, Ahmad reads out the approval and
    # talks with them. Off unless AHMAD_CALLS is 1, true, yes or on; blank, unset or anything else means off.
    ahmad_calls: bool = False
    # the owner's Google Calendar, asked only "free or busy now" before a call (see freebusy.py). Without all
    # three the calendar is not checked and the phone rings as usual.
    google_calendar_client_id: str = ""
    google_calendar_client_secret: SecretStr | None = None
    google_calendar_refresh_token: SecretStr | None = None
    # the calendar's secret iCal address, to read what is on it (agenda.py). Whoever has it can read it.
    google_calendar_ics_url: SecretStr | None = None
    # the video factory's YouTube channel (see youtube.py); `python -m ahmad.core.youtube login` fills these.
    # Videos go up as youtube_privacy says: private (the safe default), unlisted or public.
    youtube_client_id: str = ""
    youtube_client_secret: SecretStr | None = None
    youtube_refresh_token: SecretStr | None = None
    youtube_privacy: str = "private"
    # Crossposting (spec/SPEC-uploads.md, section 8). Nothing is posted anywhere until a platform's name is in
    # crosspost_to (comma separated: facebook, instagram, tiktok) AND its own settings below are filled in.
    crosspost_to: str = ""
    meta_page_id: str = ""
    meta_page_token: SecretStr | None = None
    meta_instagram_id: str = ""
    tiktok_client_key: str = ""
    tiktok_client_secret: SecretStr | None = None
    tiktok_refresh_token: SecretStr | None = None

    # opens Laree's totals and nothing else (laree.py; Laree's runbook says how to make it)
    laree_totals_key: SecretStr | None = None

    @field_validator("telegram_ringer_api_id", "telegram_ringer_owner_access", mode="before")
    @classmethod
    def _plain_number_or_zero(cls, value: object) -> object:
        """Blank (as in ahmad.env.example) or anything that is not a whole number means 0: the ring is off and
        the missing-settings message names the setting. A typo must not stop core, and is never repeated."""
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        text = str(value).strip()
        return int(text) if re.fullmatch(r"[+-]?[0-9]{1,30}", text) else 0

    @field_validator("ahmad_comfy_url")
    @classmethod
    def _comfy_only_on_this_laptop(cls, value: str) -> str:
        """Anything but an address on this laptop counts as blank: prompts go nowhere else."""
        value = value.strip().rstrip("/")
        found = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{1,5})", value)
        return value if found and 0 < int(found[1]) < 65536 else ""

    @field_validator("ahmad_calls", mode="before")
    @classmethod
    def _calls_only_when_clearly_on(cls, value: object) -> bool:
        """Blank (as in ahmad.env.example) or a typo means off, never an error that stops core, and a typo is
        never repeated. Only an explicit yes turns calling on."""
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "t", "yes", "y", "on"}

    @property
    def video_dir(self) -> Path:
        """Where the owner's brief goes, shared by both accounts (the voice files are placed in models/)."""
        return self.ahmad_work / "video"

    @property
    def speech_dir(self) -> Path:
        """The speech models the owner's `calls` step leaves for core. Only the owner can write in it."""
        return self.ahmad_work / "speech-models"

    @property
    def models_dir(self) -> Path:
        """Core's own copy of the voice files, checked against their hashes before use."""
        return self.ahmad_home / "models"

    @property
    def db_path(self) -> Path:
        return self.ahmad_home / "ahmad.db"
