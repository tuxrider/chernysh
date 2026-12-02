"""Конфигурация, приоритеты источников и секреты (ТЗ §5)."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from chernysh import config as cfg

MINIMAL_TOML = """
[provider]
active = "local"

[providers.gigachat]
kind = "gigachat"
model = "GigaChat-2-Max"

[providers.local]
kind = "openai"
base_url = "http://127.0.0.1:11434/v1"
model = "qwen2.5:14b"

[agent]
max_steps = 5
"""


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    """Временный ``config.toml`` с двумя профилями."""
    path = tmp_path / "config.toml"
    path.write_text(MINIMAL_TOML, encoding="utf-8")
    return path


def test_toml_profile_is_read(config_file: Path) -> None:
    # Act
    settings = cfg.load_settings(config_file)

    # Assert
    assert settings.active_name() == "local"
    assert settings.profile("gigachat").model == "GigaChat-2-Max"
    assert settings.agent.max_steps == 5


def test_env_overrides_config_active(config_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange: CHERNYSH_PROVIDER — имя профиля, а не секция (ТЗ §5)
    monkeypatch.setenv("CHERNYSH_PROVIDER", "gigachat")

    # Act
    settings = cfg.load_settings(config_file)

    # Assert
    assert settings.active_name() == "gigachat"


def test_missing_file_falls_back_to_defaults(tmp_path: Path) -> None:
    # Act
    settings = cfg.load_settings(tmp_path / "нет-такого.toml")

    # Assert: профиль существует, приложение стартует «вслепую» без конфига (§13 шаг 1)
    assert set(settings.providers) >= {"gigachat", "local"}
    assert settings.loaded_from is None


def test_gigachat_env_variables_patch_profile(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: совместимость с официальным SDK (ТЗ §5)
    monkeypatch.setenv("GIGACHAT_MODEL", "GigaChat-3-Ultra")
    monkeypatch.setenv("GIGACHAT_SCOPE", "GIGACHAT_API_B2B")
    monkeypatch.setenv("GIGACHAT_CA_BUNDLE_PATH", "/tmp/ca.pem")

    # Act
    profile = cfg.load_settings(config_file).profile("gigachat")

    # Assert
    assert profile.model == "GigaChat-3-Ultra"
    assert profile.scope == "GIGACHAT_API_B2B"
    assert profile.ca_bundle == "/tmp/ca.pem"


def test_openai_base_url_creates_local_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Arrange: профиля ``local`` нет, но сервер указан переменной (§5)
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:8080/v1")
    monkeypatch.setenv("OPENAI_MODEL", "llama3")

    # Act
    settings = cfg.load_settings(tmp_path / "absent.toml")

    # Assert
    assert settings.profile("local").base_url == "http://localhost:8080/v1"
    assert settings.profile("local").model == "llama3"


def test_openai_env_does_not_override_existing_profile(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:8080/v1")

    # Act
    settings = cfg.load_settings(config_file)

    # Assert: конфиг сильнее домысла — профиль из файла не перезаписывается
    assert settings.profile("local").base_url == "http://127.0.0.1:11434/v1"


def test_secret_from_env_wins(config_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env")
    settings = cfg.load_settings(config_file)

    # Act / Assert (порядок: env → keyring → конфиг)
    assert cfg.get_secret("local", settings) == "sk-env"


def test_gigachat_credentials_are_normalised_to_base64() -> None:
    # Act
    from_pair = cfg.normalize_gigachat_credentials("client:secret")
    passthrough = cfg.normalize_gigachat_credentials("Y2xpZW50OnNlY3JldA==")

    # Assert: принимаем и пару, и уже base64 — формат переменной в api.yml не описан
    assert base64.b64decode(from_pair).decode() == "client:secret"
    assert passthrough == "Y2xpZW50OnNlY3JldA=="


def test_gigachat_secret_env_is_normalised_on_read(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", "client:secret")

    # Act
    secret = cfg.get_secret("gigachat", cfg.load_settings(config_file))

    # Assert
    assert secret == base64.b64encode(b"client:secret").decode()


def test_secret_from_keyring_before_config(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: в конфиге лежит api_key, в keyring — другой
    _add_api_key(config_file, "sk-config")
    settings = cfg.load_settings(config_file)
    monkeypatch.setattr(cfg, "_keyring_backend", lambda: FakeKeyring({"chernysh:local": "sk-ring"}))

    # Act
    secret = cfg.get_secret("local", settings)

    # Assert: keyring важнее файла (§5)
    assert secret == "sk-ring"


def test_secret_from_config_when_keyring_empty(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    _add_api_key(config_file, "sk-config")
    monkeypatch.setattr(cfg, "_keyring_backend", lambda: None)
    settings = cfg.load_settings(config_file)

    # Act / Assert: резервный путь — значение из файла
    assert cfg.get_secret("local", settings) == "sk-config"


def test_secret_is_not_printed(config_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    _add_api_key(config_file, "sk-secret-value")
    settings = cfg.load_settings(config_file)

    # Act / Assert (инвариант §1.2.5): секрет не попадает в repr и в dump
    profile = settings.profile("local")
    assert "sk-secret-value" not in repr(profile)
    assert "sk-secret-value" not in str(profile.model_dump())


def test_ca_bundle_prefers_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----", encoding="utf-8")
    monkeypatch.setenv("GIGACHAT_CA_BUNDLE_PATH", str(ca))

    # Act
    path, source = cfg.resolve_ca_bundle("")

    # Assert
    assert path == ca
    assert source == "doctor.ca_env"


def test_ca_bundle_falls_back_to_system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(cfg, "bundled_ca_path", lambda: tmp_path / "absent.pem")

    # Act
    path, source = cfg.resolve_ca_bundle("")

    # Assert: отсутствие бандла — не ошибка, но ``doctor`` подсветит риск (§18)
    assert path is None
    assert source == "doctor.ca_system"


def test_explicit_profile_ca_wins_over_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    env_ca = tmp_path / "env.pem"
    profile_ca = tmp_path / "profile.pem"
    env_ca.write_text("x", encoding="utf-8")
    profile_ca.write_text("x", encoding="utf-8")
    monkeypatch.setenv("GIGACHAT_CA_BUNDLE_PATH", str(env_ca))

    # Act
    path, _ = cfg.resolve_ca_bundle(str(profile_ca))

    # Assert
    assert path == profile_ca


def test_init_config_creates_file_and_keeps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    target = tmp_path / "sub" / "config.toml"
    monkeypatch.setenv("CHERNYSH_CONFIG", str(target))

    # Act
    first, created = cfg.init_config()
    _second, created_again = cfg.init_config()

    # Assert: перезапись только по ``--force``
    assert (first, created) == (target, True)
    assert created_again is False
    assert "[providers.gigachat]" in target.read_text(encoding="utf-8")


def test_settings_survive_unknown_keys(tmp_path: Path) -> None:
    # Arrange: конфиг из будущей версии приложения не должен ронять Ф0
    path = tmp_path / "config.toml"
    path.write_text(
        '[provider]\nactive = "gigachat"\n\n[voices]\nmood = "calm"\n', encoding="utf-8"
    )

    # Act
    settings = cfg.load_settings(path)

    # Assert
    assert settings.active_name() == "gigachat"


def _add_api_key(path: Path, value: str) -> None:
    """Дописать ``api_key`` в профиль ``local`` временного конфига."""
    text = path.read_text(encoding="utf-8").replace(
        'kind = "openai"', f'kind = "openai"\napi_key = "{value}"', 1
    )
    path.write_text(text, encoding="utf-8")


class FakeKeyring:
    """Минимальная замена keyring: записи по имени сервиса (ТЗ §5)."""

    def __init__(self, data: dict[str, str]) -> None:
        self.data = data

    def get_password(self, service: str, username: str) -> str | None:
        del username
        return self.data.get(service)

    def set_password(self, service: str, username: str, value: str) -> None:
        del username
        self.data[service] = value

    def delete_password(self, service: str, username: str) -> None:
        del username
        self.data.pop(service, None)
