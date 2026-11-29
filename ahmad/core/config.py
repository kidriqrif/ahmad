"""Settings, read from the process environment (systemd fills it from `ahmad.env`) and, for commands run
outside the service such as `ahmad doctor`, from ~/.ahmad/ahmad.env directly. The environment wins."""

from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", env_file=Path.home() / ".ahmad" / "ahmad.env")

    # AHMAD_* paths; tests point them at temp dirs
    ahmad_home: Path = Path.home() / ".ahmad"
    ahmad_work: Path = Path("/srv/ahmad-work")
    ahmad_ipc_dir: Path = Path("/run/ahmad")
    # the only account allowed on the core socket; matches OWNER in ops/ahmad-root-setup.sh
    ahmad_owner: str = "kidriqrif"

    ahmad_ollama_url: str = "http://127.0.0.1:11434"
    ahmad_searxng_url: str = "http://127.0.0.1:8888"
    ahmad_local_model: str = "llama3.2:3b"
    ahmad_nim_url: str = "https://integrate.api.nvidia.com/v1"
    ahmad_nim_model: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    ahmad_claude_model: str = "sonnet"
    # Singapore by default (Open-Meteo)
    ahmad_lat: float = 1.29
    ahmad_lon: float = 103.85
    ahmad_place: str = "Singapore"

    # secrets: SecretStr keeps them out of repr, logs and the audit log
    nvidia_api_key: SecretStr | None = None
    telegram_bot_token: SecretStr | None = None
    gmail_app_password: SecretStr | None = None

    @property
    def db_path(self) -> Path:
        return self.ahmad_home / "ahmad.db"

    @property
    def socket_path(self) -> Path:
        return self.ahmad_ipc_dir / "core.sock"
