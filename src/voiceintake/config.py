# SPDX-License-Identifier: AGPL-3.0-or-later
"""Application settings (design D18). Every key is an environment variable of the same name."""

from collections.abc import Iterator
from functools import lru_cache
from typing import Any

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def _split(value: str, *, lower: bool = False) -> list[str]:
    items = [part.strip() for part in value.split(",")]
    return [i.lower() if lower else i for i in items if i]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # General
    TZ: str = "UTC"
    HOST_UID: int = 1000
    HOST_GID: int = 1000

    # Device and transfer
    DEVICE_LABEL: str = "IC RECORDER"
    DEVICE_MOUNT_ROOT: str = "/run/media/immersinn"
    DEVICE_AUDIO_EXTENSIONS: str = "mp3,wav"
    DEVICE_EXCLUDE_FOLDERS: str = "RADIO01"
    TRIGGER_POLL_S: int = 5

    # Data directories
    RAW_DATA_DIR: str = "raw-data"
    TRANSCRIPTS_DIR: str = "transcriptions"
    LOGS_DIR: str = "logs"

    # Job queue and worker
    JOB_LEASE_S: int = 120
    JOB_HEARTBEAT_S: int = 30
    JOB_MAX_ATTEMPTS: int = 3
    TRANSCRIBE_CONCURRENCY: int = 1
    TAG_CONCURRENCY: int = 2

    # Transcription
    STT_ENGINE: str = "parakeet"
    # The only model the worker image ships; an older value in `.env` is accepted here and refused by the worker (D1)
    STT_MODEL: str = "FluidVoice-Labs/fluid-speech-pro-onnx"
    STT_THREADS: int = 8
    STT_CHUNK_MAX_S: int = 30

    # Model comparison (`vi compare`, the `compare` Compose service)
    COMPARE_THREADS: int = Field(default=12, ge=1)

    # Tagging
    LLM_PROVIDER: str = "anthropic"
    LLM_MODEL: str = "claude-haiku-5-5"
    LLM_TRANSPORT_RETRIES: int = Field(default=3, ge=0, le=10)
    TAG_N_CHARS: int = Field(default=2000, gt=0, le=20000)
    TAG_T_HIGH: float = Field(default=0.80, ge=0.0, le=1.0)
    TAG_MAX_REPAIRS: int = Field(default=2, ge=0, le=10)
    REVIEWER_NAME: str = "local"

    # Fakes: for throwaway test stacks only (STT_ENGINE=fake, LLM_PROVIDER=fake); refused unless VI_ALLOW_FAKES is true
    VI_ALLOW_FAKES: bool = False
    FAKE_FIXTURES: str | None = None

    # API: Host and Origin allow-list (security finding F1); `api` is the Compose service name
    API_ALLOWED_HOSTS: str = "127.0.0.1,localhost,api"

    # UI and metrics
    UI_POLL_S: int = 5
    METRICS_GAUGE_S: int = 30

    # Telemetry
    OTEL_EXPORTER_OTLP_ENDPOINT: str = "http://otel-collector:4318"
    OTEL_FILE_ROTATE_MB: int = 50
    OTEL_FILE_KEEP: int = 10
    JAEGER_URL: str | None = None

    # Database
    POSTGRES_USER: str = "voiceintake"
    POSTGRES_DB: str = "voiceintake"
    POSTGRES_HOST: str = "postgres"
    DATABASE_URL: str | None = None

    # Secrets
    ANTHROPIC_API_KEY: SecretStr | None = None
    POSTGRES_PASSWORD: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def _heartbeat_inside_lease(self) -> Settings:
        if self.JOB_HEARTBEAT_S >= self.JOB_LEASE_S:
            raise ValueError(
                f"JOB_HEARTBEAT_S ({self.JOB_HEARTBEAT_S}) must be less than JOB_LEASE_S ({self.JOB_LEASE_S}),"
                " or a running job's lease expires before it is renewed"
            )
        return self

    @model_validator(mode="after")
    def _hosts_not_empty(self) -> Settings:
        if not _split(self.API_ALLOWED_HOSTS):
            raise ValueError("API_ALLOWED_HOSTS needs at least one host name, or every request is refused with 400")
        return self

    @model_validator(mode="after")
    def _fakes_need_opt_in(self) -> Settings:
        fakes = [
            name
            for name, value in (("STT_ENGINE", self.STT_ENGINE), ("LLM_PROVIDER", self.LLM_PROVIDER))
            if value == "fake"
        ]
        if fakes and not self.VI_ALLOW_FAKES:
            raise ValueError(
                f"{' and '.join(f'{name}=fake' for name in fakes)} needs VI_ALLOW_FAKES=true:"
                " the fakes are for throwaway test stacks and would hide real recordings behind canned answers"
            )
        return self

    @property
    def audio_extensions(self) -> list[str]:
        return _split(self.DEVICE_AUDIO_EXTENSIONS, lower=True)

    @property
    def exclude_folders(self) -> list[str]:
        return _split(self.DEVICE_EXCLUDE_FOLDERS)

    @property
    def allowed_hosts(self) -> list[str]:
        return _split(self.API_ALLOWED_HOSTS, lower=True)

    def __repr_args__(self) -> Iterator[tuple[str | None, Any]]:
        for name, value in super().__repr_args__():
            yield name, (_redact_url(value) if name == "DATABASE_URL" and isinstance(value, str) else value)

    @property
    def database_url(self) -> str:
        if self.DATABASE_URL:
            return self.DATABASE_URL
        password = self.POSTGRES_PASSWORD.get_secret_value()
        return f"postgresql+psycopg://{self.POSTGRES_USER}:{password}@{self.POSTGRES_HOST}:5432/{self.POSTGRES_DB}"

    def public_dict(self) -> dict[str, object]:
        """Every non-secret field, for `GET /config` and `vi config`."""
        public = {k: v for k, v in self.model_dump().items() if k not in _SECRETS}
        url = public.get("DATABASE_URL")
        if isinstance(url, str) and url:
            public["DATABASE_URL"] = _redact_url(url)
        return public


_SECRET_QUERY = ("password", "passwd", "secret", "token", "key")


def _redact_url(url: str) -> str:
    """The URL without its userinfo password or any password/secret/token-like query value."""
    if not url:
        return url
    try:
        parsed = make_url(url)
        query = {k: ("***" if any(w in k.lower() for w in _SECRET_QUERY) else v) for k, v in parsed.query.items()}
        return parsed.set(query=query).render_as_string(hide_password=True)
    except ArgumentError:
        return "<unparseable>"  # never echo a string we could not redact


_SECRETS = frozenset({"ANTHROPIC_API_KEY", "POSTGRES_PASSWORD"})


@lru_cache
def get_settings() -> Settings:
    return Settings()
