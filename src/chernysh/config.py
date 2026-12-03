"""Конфигурация, пути и секреты (ТЗ §5).

Приоритет: переменные окружения → профиль в ``config.toml`` → значения по
умолчанию. Секреты — только в keyring (Windows Credential Manager / Secret
Service), запись ``chernysh:<profile>``; в лог и вывод не попадают (инвариант
§1.2.5). Запись конфига из приложения не требуется в Ф0: файл создаётся
командой ``chernysh config init`` шаблонным текстом, без TOML-сериализатора
(новой зависимости — ТЗ §17.2).
"""

from __future__ import annotations

import base64
import os
import sys
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

APP_NAME = "chernysh"
KEYRING_PREFIX = "chernysh"
OPENAI_DEFAULT_BASE_URL = "http://127.0.0.1:11434/v1"
GIGACHAT_API_BASE = "https://api.giga.chat"
GIGACHAT_AUTH_BASE = "https://ngw.devices.sberbank.ru:9443"
GIGACHAT_MODELS = ("GigaChat-2", "GigaChat-2-Pro", "GigaChat-2-Max", "GigaChat-3-Ultra")

Kind = Literal["gigachat", "openai"]
ProtocolName = Literal["auto", "v1", "v2"]
SupportName = Literal[
    "stream",
    "tools",
    "parallel_tool_calls",
    "json_schema",
    "reasoning",
    "images",
    "files",
    "token_count",
]


def _is_windows() -> bool:
    return sys.platform == "win32"


def config_dir() -> Path:
    """%APPDATA%\\chernysh (Windows) или $XDG_CONFIG_HOME/chernysh (Linux)."""
    if _is_windows():
        root = os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")
        return Path(root) / APP_NAME
    root = os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
    return Path(root) / APP_NAME


def data_dir() -> Path:
    if _is_windows():
        root = os.environ.get("LOCALAPPDATA") or config_dir().parent / APP_NAME
        return Path(root) / APP_NAME
    root = os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")
    return Path(root) / APP_NAME


def state_dir() -> Path:
    """История ввода (§11) — без секретов."""
    if _is_windows():
        return data_dir() / "state"
    root = os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state")
    return Path(root) / APP_NAME


def config_path() -> Path:
    override = os.environ.get("CHERNYSH_CONFIG")
    if override:
        return Path(override).expanduser()
    return config_dir() / "config.toml"


def data_db_path() -> Path:
    return data_dir() / "data.db"


def speech_log_path() -> Path:
    return data_dir() / "speech.log"


def bundled_ca_path() -> Path:
    """``packaging/certs/russian_trusted_root_ca.pem`` рядом с пакетом (ТЗ §4.2)."""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "packaging" / "certs" / "russian_trusted_root_ca.pem"
        if candidate.is_file():
            return candidate
    return (
        Path(__file__).resolve().parent.parent.parent
        / "packaging"
        / "certs"
        / ("russian_trusted_root_ca.pem")
    )


def resolve_ca_bundle(explicit: str = "") -> tuple[Path | None, str]:
    """Найти CA-бандл. Порядок: явный путь → env → бандл пакета → система (§4.2).

    Args:
        explicit: значение ``ca_bundle`` из профиля.

    Returns:
        ``(путь или None, ключ i18n с описанием источника)``.
    """
    candidates: tuple[tuple[str, str], ...] = (
        (explicit, "doctor.ca_env"),
        (os.environ.get("GIGACHAT_CA_BUNDLE_PATH", ""), "doctor.ca_env"),
        (str(bundled_ca_path()), "doctor.ca_bundled"),
    )
    for value, source_key in candidates:
        if not value:
            continue
        path = Path(value).expanduser()
        if path.is_file():
            return path, source_key
    return None, "doctor.ca_system"


def verify_paths_writable(path: Path) -> bool:
    """Проверка прав на запись в sandbox без создания мусора (§5, ``doctor``)."""
    probe = path / ".chernysh-write-probe"
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe.write_text("", encoding="utf-8")
    except OSError:
        return False
    try:
        probe.unlink()
    except OSError:
        return True
    return True


class ProviderProfile(BaseModel):
    """Профиль провайдера (ТЗ §5, пример ``config.toml``)."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    kind: Kind = "gigachat"
    model: str = ""
    protocol: ProtocolName = "auto"
    scope: str = "GIGACHAT_API_PERS"
    base_url: str | None = None
    api_key: SecretStr | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    supports: list[SupportName] = Field(default_factory=list)
    timeout_s: float = 120.0
    update_interval_ms: int = 600
    ca_bundle: str = ""
    temperature: float | None = 0.3
    top_p: float | None = None
    max_tokens: int | None = 1200
    #: сервер потребовал ``max_completion_tokens`` — запоминаем флаг (ТЗ §4.3)
    use_max_completion_tokens: bool = False


class ProviderSelection(BaseModel):
    model_config = ConfigDict(extra="allow")

    active: str = "gigachat"


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    sandbox_root: str = "~"
    max_steps: int = 12
    approve: Literal["always", "writes", "never"] = "always"
    tool_timeout_s: int = 30
    #: потолок токенов истории в запросе; ТЗ задаёт окно в сообщениях (§6.1),
    #: это — страховка харнеса, а не требование
    context_tokens: int = 8000


class SpeechConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    source: Literal["sr", "tts", "off"] = "sr"
    verbosity: Literal["brief", "normal", "detailed"] = "normal"
    rate: int = Field(default=0, ge=-100, le=100)
    backend: str = ""


class UiConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    theme: Literal["high-contrast", "system"] = "high-contrast"
    font_scale: float = Field(default=1.0, ge=0.5, le=3.0)
    locale: str = "ru"


class TomlSettingsSource(PydanticBaseSettingsSource):
    """Слой ``config.toml``; отсутствие файла — не ошибка (первый запуск)."""

    def __init__(self, settings_cls: type[BaseSettings], path: Path) -> None:
        super().__init__(settings_cls)
        self.path = path

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            with self.path.open("rb") as handle:
                return tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError):
            return {}


class Settings(BaseSettings):
    """Верхний уровень конфигурации."""

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False, populate_by_name=True)

    provider: ProviderSelection = Field(default_factory=ProviderSelection)
    providers: dict[str, ProviderProfile] = Field(default_factory=dict)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    speech: SpeechConfig = Field(default_factory=SpeechConfig)
    ui: UiConfig = Field(default_factory=UiConfig)

    #: путь, из которого прочитан конфиг (``None`` — файла нет, только дефолты)
    loaded_from: Path | None = None

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Источники: явный init → ``config.toml`` → дефолты (ТЗ §5).

        Generic env-слой выключен намеренно: ``CHERNYSH_PROVIDER`` — это имя
        профиля, а не секция ``[provider]``, и pydantic-settings пытался бы
        распаковать его как JSON. Список переменных закрыт и перечислен в §5,
        поэтому его налагает :func:`_apply_env` — точечно и предсказуемо.
        """
        return (init_settings, TomlSettingsSource(settings_cls, config_path()))

    # --- доступ к профилям --------------------------------------------------

    def profile(self, name: str | None = None) -> ProviderProfile:
        key = name or self.provider.active
        if key not in self.providers:
            raise KeyError(key)
        return self.providers[key]

    def active_name(self) -> str:
        return self.provider.active

    def with_active(self, name: str) -> Settings:
        """Сменить активный профиль — как ``--provider`` (ТЗ §5)."""
        return self.model_copy(
            update={"provider": self.provider.model_copy(update={"active": name})}
        )

    def with_model(self, model: str) -> Settings:
        """Модель активного профиля — как ``--model``, без записи в файл (ТЗ §5)."""
        name = self.active_name()
        if name not in self.providers:
            raise KeyError(name)
        return self.with_profile(name, self.providers[name].model_copy(update={"model": model}))

    def with_profile(self, name: str, profile: ProviderProfile) -> Settings:
        providers = dict(self.providers)
        providers[name] = profile
        return self.model_copy(update={"providers": providers})


def default_providers() -> dict[str, ProviderProfile]:
    """Профили по умолчанию, если конфиг не найден (ТЗ §5).

    ``OPENAI_BASE_URL`` учитывается здесь: профиля из файла ещё нет, и переменная
    — единственный указатель на сервер.
    """
    return {
        "gigachat": ProviderProfile(kind="gigachat", model="GigaChat-2"),
        "local": ProviderProfile(
            kind="openai",
            base_url=os.environ.get("OPENAI_BASE_URL") or OPENAI_DEFAULT_BASE_URL,
            model=os.environ.get("OPENAI_MODEL") or "qwen2.5:14b",
            timeout_s=180.0,
        ),
    }


def load_settings(path: Path | None = None) -> Settings:
    """Прочитать конфиг и наложить переменные окружения (ТЗ §5).

    Args:
        path: явный путь к ``config.toml``; иначе :func:`config_path`.

    Returns:
        Настройку с гарантированно непустым ``providers``: дефолтный
        ``gigachat`` + ``local`` добавляются, если их нет в файле.
    """
    target = path or config_path()
    if path is not None:
        os.environ["CHERNYSH_CONFIG"] = str(path)
    settings = Settings(loaded_from=target if target.is_file() else None)
    settings = _apply_env(settings)
    if not settings.providers:
        settings = settings.model_copy(update={"providers": default_providers()})
    return ensure_env_profiles(settings)


def _apply_env(settings: Settings) -> Settings:
    updates: dict[str, Any] = {}
    active = os.environ.get("CHERNYSH_PROVIDER")
    if active:
        selection = settings.provider.model_copy(update={"active": active})
        updates["provider"] = selection
    model = os.environ.get("GIGACHAT_MODEL")
    scope = os.environ.get("GIGACHAT_SCOPE")
    ca = os.environ.get("GIGACHAT_CA_BUNDLE_PATH")
    if model or scope or ca:
        providers = dict(settings.providers)
        for name, profile in providers.items():
            if profile.kind != "gigachat":
                continue
            patch: dict[str, Any] = {}
            if model:
                patch["model"] = model
            if scope:
                patch["scope"] = scope
            if ca:
                patch["ca_bundle"] = ca
            providers[name] = profile.model_copy(update=patch)
        updates["providers"] = providers
    return settings.model_copy(update=updates) if updates else settings


def ensure_env_profiles(settings: Settings) -> Settings:
    """Создать профиль ``local`` на лету, если его нет, но задан ``OPENAI_BASE_URL`` (§5).

    Существующий профиль не трогается: значение из ``config.toml`` важнее
    переменной — иначе файл терял бы смысл.
    """
    base_url = os.environ.get("OPENAI_BASE_URL")
    if not base_url or "local" in settings.providers:
        return settings
    providers = dict(settings.providers)
    providers["local"] = ProviderProfile(
        kind="openai",
        base_url=base_url,
        model=os.environ.get("OPENAI_MODEL", ""),
        timeout_s=180.0,
    )
    return settings.model_copy(update={"providers": providers})


# --- секреты ---------------------------------------------------------------


def keyring_name(profile: str) -> str:
    return f"{KEYRING_PREFIX}:{profile}"


def _keyring_errors() -> tuple[type[BaseException], ...]:
    """Корректно типизированный список ошибок keyring (скилл: ловить точно)."""
    try:
        from keyring.errors import KeyringError
    except ImportError:  # pragma: no cover - пакет в зависимостях
        return (RuntimeError, OSError)
    return (KeyringError, RuntimeError, OSError)


def _keyring_backend() -> Any | None:
    """Рабочий бэкенд keyring или ``None`` (голая CI-коробка, нет Secret Service).

    Проверяется чтение тестовой записи: на Windows без Credential Manager
    keyring падает при обращении, а не при импорте.
    """
    try:
        import keyring
    except ImportError:
        return None
    try:
        keyring.get_password(keyring_name("probe"), "probe")
    except _keyring_errors():
        return None
    return keyring


def keyring_available() -> bool:
    return _keyring_backend() is not None


def get_secret(profile: str, settings: Settings) -> str:
    """Резолвить секрет профиля: env → keyring → ``api_key`` из конфига (§5).

    Возвращает пустую строку, если секрета нет: для ``openai`` это легальный
    случай локального сервера без авторизации, для ``gigachat`` — сигнал
    подсказать ``chernysh config set-key``.
    """
    try:
        resolved = settings.profile(profile)
    except KeyError:
        resolved = ProviderProfile()
    if resolved.kind == "gigachat":
        env_value = os.environ.get("GIGACHAT_CREDENTIALS", "")
        if env_value:
            return normalize_gigachat_credentials(env_value)
    else:
        env_value = os.environ.get("OPENAI_API_KEY", "")
        if env_value:
            return env_value
    backend = _keyring_backend()
    if backend is not None:
        stored = backend.get_password(keyring_name(profile), "key")
        if stored:
            return str(stored)
    if resolved.api_key is not None:
        return resolved.api_key.get_secret_value()
    return ""


def normalize_gigachat_credentials(value: str) -> str:
    """``GIGACHAT_CREDENTIALS`` приводят к base64 от ``client_id:client_secret``.

    Формат переменной в ``api.yml`` не описан — принимаем и base64, и парный
    ``id:secret``; расхождение зафиксировано в docs/adr (ТЗ §17.11, §19).
    """
    candidate = value.strip()
    if ":" in candidate:
        return base64.b64encode(candidate.encode("utf-8")).decode("ascii")
    return candidate


def set_secret(profile: str, value: str) -> bool:
    """Сохранить секрет в keyring. ``False`` — если хранилище недоступно.

    В лог и вывод попадает только факт сохранения, не значение (§1.2.5).
    """
    backend = _keyring_backend()
    if backend is None:
        return False
    try:
        backend.set_password(keyring_name(profile), "key", value)
    except _keyring_errors():
        return False
    return True


def delete_secret(profile: str) -> bool:
    backend = _keyring_backend()
    if backend is None:
        return False
    try:
        backend.delete_password(keyring_name(profile), "key")
    except _keyring_errors():
        return False
    return True


# --- шаблон конфига --------------------------------------------------------

CONFIG_TEMPLATE = """# Chernysh — конфигурация (ТЗ §5).
# Секреты здесь не храните: chernysh config set-key --profile <имя>.
[provider]
active = "gigachat"          # имя активного профиля, F4 меняет на лету

[providers.gigachat]
kind = "gigachat"
model = "GigaChat-2"
protocol = "auto"             # auto | v1 | v2
scope = "GIGACHAT_API_PERS"
ca_bundle = ""                # пусто = автопоиск
update_interval_ms = 600
temperature = 0.3
max_tokens = 1200

[providers.local]
kind = "openai"
base_url = "http://127.0.0.1:11434/v1"
model = "qwen2.5:14b"
supports = []                 # [] = автопроба
timeout_s = 180

[agent]
sandbox_root = "~"
max_steps = 12
approve = "always"
tool_timeout_s = 30

[speech]
source = "sr"
verbosity = "normal"
rate = 0

[ui]
theme = "high-contrast"
font_scale = 1.0
locale = "ru"
"""


def init_config(*, force: bool = False) -> tuple[Path, bool]:
    """Создать файл конфига из шаблона. Возвращает ``(путь, создан)``."""
    path = config_path()
    if path.exists() and not force:
        return path, False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(CONFIG_TEMPLATE, encoding="utf-8")
    return path, True


__all__ = [
    "APP_NAME",
    "CONFIG_TEMPLATE",
    "GIGACHAT_API_BASE",
    "GIGACHAT_AUTH_BASE",
    "GIGACHAT_MODELS",
    "AgentConfig",
    "ProviderProfile",
    "ProviderSelection",
    "Settings",
    "SpeechConfig",
    "TomlSettingsSource",
    "UiConfig",
    "config_dir",
    "config_path",
    "data_db_path",
    "data_dir",
    "delete_secret",
    "ensure_env_profiles",
    "get_secret",
    "init_config",
    "keyring_available",
    "keyring_name",
    "load_settings",
    "normalize_gigachat_credentials",
    "resolve_ca_bundle",
    "set_secret",
    "speech_log_path",
    "state_dir",
    "verify_paths_writable",
]
