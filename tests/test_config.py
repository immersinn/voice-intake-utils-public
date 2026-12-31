# SPDX-License-Identifier: AGPL-3.0-or-later
import pytest

from voiceintake.config import Settings, get_settings


def make() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in Settings.model_fields:
        monkeypatch.delenv(key, raising=False)


def test_defaults() -> None:
    s = make()
    assert s.TZ == "UTC"
    assert (s.HOST_UID, s.HOST_GID) == (1000, 1000)
    assert s.DEVICE_LABEL == "IC RECORDER"
    assert s.JOB_LEASE_S == 120
    assert s.JOB_HEARTBEAT_S == 30
    assert s.TAG_T_HIGH == 0.80
    assert s.STT_MODEL == "FluidVoice-Labs/fluid-speech-pro-onnx"
    assert s.LLM_MODEL == "claude-haiku-5-5"
    assert s.OTEL_EXPORTER_OTLP_ENDPOINT == "http://otel-collector:4318"
    assert s.JAEGER_URL is None
    assert s.ANTHROPIC_API_KEY is None
    assert s.COMPARE_THREADS == 12


@pytest.mark.parametrize("heartbeat", [120, 300])
def test_heartbeat_must_be_shorter_than_lease(monkeypatch: pytest.MonkeyPatch, heartbeat: int) -> None:
    monkeypatch.setenv("JOB_HEARTBEAT_S", str(heartbeat))
    with pytest.raises(ValueError, match="JOB_HEARTBEAT_S .* must be less than JOB_LEASE_S"):
        make()
    monkeypatch.setenv("JOB_LEASE_S", "600")
    assert make().JOB_HEARTBEAT_S == heartbeat


def test_list_properties() -> None:
    s = make()
    assert s.audio_extensions == ["mp3", "wav"]
    assert s.exclude_folders == ["RADIO01"]


def test_list_properties_normalise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEVICE_AUDIO_EXTENSIONS", " MP3, ,Wav,")
    monkeypatch.setenv("DEVICE_EXCLUDE_FOLDERS", "A, B ,")
    s = make()
    assert s.audio_extensions == ["mp3", "wav"]
    assert s.exclude_folders == ["A", "B"]


def test_database_url_built_from_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "pw")
    monkeypatch.setenv("POSTGRES_HOST", "db")
    assert make().database_url == "postgresql+psycopg://voiceintake:pw@db:5432/voiceintake"


def test_database_url_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h:1/d")
    assert make().database_url == "postgresql+psycopg://u:p@h:1/d"


def test_public_dict_redacts_database_url_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:secret@h/db")
    url = str(make().public_dict()["DATABASE_URL"])
    assert "secret" not in url
    assert "@h/db" in url


def test_public_dict_excludes_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setenv("POSTGRES_PASSWORD", "pw")
    public = make().public_dict()
    assert "ANTHROPIC_API_KEY" not in public
    assert "POSTGRES_PASSWORD" not in public
    assert public["TZ"] == "UTC"
    assert "sk-secret" not in repr(public)


def test_get_settings_cached() -> None:
    get_settings.cache_clear()
    assert get_settings() is get_settings()
    get_settings.cache_clear()


@pytest.mark.parametrize("name", ["STT_ENGINE", "LLM_PROVIDER"])
def test_fakes_are_refused_without_opt_in(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, "fake")
    with pytest.raises(ValueError, match=f"{name}=fake needs VI_ALLOW_FAKES=true"):
        make()
    monkeypatch.setenv("VI_ALLOW_FAKES", "true")
    assert make().VI_ALLOW_FAKES is True


def test_both_fakes_are_named_and_defaults_are_off(monkeypatch: pytest.MonkeyPatch) -> None:
    assert make().VI_ALLOW_FAKES is False
    assert make().FAKE_FIXTURES is None
    monkeypatch.setenv("STT_ENGINE", "fake")
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    with pytest.raises(ValueError, match="STT_ENGINE=fake and LLM_PROVIDER=fake"):
        make()


def test_allowed_hosts_default_and_split(monkeypatch: pytest.MonkeyPatch) -> None:
    assert make().allowed_hosts == ["127.0.0.1", "localhost", "api"]
    monkeypatch.setenv("API_ALLOWED_HOSTS", " Vi.Local , ,localhost")
    assert make().allowed_hosts == ["vi.local", "localhost"]


@pytest.mark.parametrize("value", ["", " ", ",", " , ,"])
def test_empty_allowed_hosts_is_refused(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("API_ALLOWED_HOSTS", value)
    with pytest.raises(ValueError, match="API_ALLOWED_HOSTS needs at least one host"):
        make()


@pytest.mark.parametrize(
    ("key", "value"),
    [("TAG_N_CHARS", "0"), ("TAG_N_CHARS", "-5"), ("TAG_N_CHARS", "20001"), ("TAG_T_HIGH", "1.5"),
     ("TAG_MAX_REPAIRS", "-1"), ("LLM_TRANSPORT_RETRIES", "-1"), ("LLM_TRANSPORT_RETRIES", "99")],
)  # fmt: skip
def test_tagging_numbers_are_bounded(monkeypatch: pytest.MonkeyPatch, key: str, value: str) -> None:
    monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match=key):
        make()


def test_database_url_password_never_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:hunter2@h:5432/db?password=hunter3&sslmode=require")
    s = make()
    shown = [repr(s), str(s), str(s.public_dict())]
    for text in shown:
        assert "hunter2" not in text
        assert "hunter3" not in text
    assert s.public_dict()["DATABASE_URL"] == "postgresql+psycopg://u:***@h:5432/db?password=%2A%2A%2A&sslmode=require"
    assert s.database_url.endswith("password=hunter3&sslmode=require") or "hunter3" in s.database_url


def test_database_url_unparseable_is_not_echoed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "not a url hunter2")
    assert "hunter2" not in repr(make())


def test_compare_threads_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COMPARE_THREADS", "8")
    assert make().COMPARE_THREADS == 8
    assert make().public_dict()["COMPARE_THREADS"] == 8


@pytest.mark.parametrize("value", ["0", "-1", "many", ""])
def test_invalid_compare_threads_name_the_key(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("COMPARE_THREADS", value)
    with pytest.raises(ValueError, match="COMPARE_THREADS"):
        make()
