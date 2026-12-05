"""Точка входа CLI: ``ask``, ``chat``, ``doctor``, ``config`` (ТЗ §2, §5, §11).

``chat`` — line-mode из Ф1; ``web`` и ``tui`` объявлены, но относятся к Ф3/Ф4 и
честно об этом сообщают: порядок фаз строгий (ТЗ §16).

Правила слоя: строки — только через ``i18n`` (§17.5); печать — здесь, логика —
в ``core`` (§17.3); отмена — ``Ctrl+C`` для line-mode с сохранением частичного
ответа (§6.1).
"""

from __future__ import annotations

import asyncio
import contextlib
import getpass
import platform
import sqlite3
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import typer

from . import __version__
from .a11y.announce import pick_backend, screen_reader
from .a11y.backends.base import BackendUnavailable
from .a11y.backends.nvda import installed as nvda_installed
from .config import (
    GIGACHAT_API_BASE,
    ProviderProfile,
    Settings,
    config_path,
    data_db_path,
    get_secret,
    init_config,
    keyring_available,
    load_settings,
    resolve_ca_bundle,
    set_secret,
    speech_log_path,
    verify_paths_writable,
)
from .core.capabilities import (
    PROBE_TTL_S,
    CapabilitiesCache,
    ProbeResult,
    SettingCache,
    cache_key,
    probe,
)
from .core.events import spoken_for
from .core.provider import LLMProvider, ProviderError
from .core.registry import ProviderRegistry
from .core.session import Sessions
from .frontends.cli import plain, quiet_color_env
from .i18n import Translator, translator

# typer намеренно считает CI «терминалом» (`FORCE_TERMINAL = True` при
# `GITHUB_ACTIONS`/`FORCE_COLOR`/`PY_COLORS`): в не-TTY выводе включается цвет, а
# таблица справки сжимается до 80 колонок и теряет имена опций. Для нас это два
# нарушения сразу: §11 обещает плоский вывод, и проверка текста `--help`
# превращается в проверку ширины. Возвращаем автоопределение.
with contextlib.suppress(ImportError, AttributeError):
    from typer import rich_utils as _typer_rich

    _typer_rich.FORCE_TERMINAL = None

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Chernysh — доступный агентный харнес (GigaChat + OpenAI-совместимые API).",
)
config_cmd = typer.Typer(no_args_is_help=True, help="Конфигурация и секреты (ТЗ §5).")
app.add_typer(config_cmd, name="config")


@app.callback(invoke_without_command=True)  # нужно для `--version` (§14)
def _utf8_output(
    show_version: bool = typer.Option(
        False, "--version", help="Версия и выход — для дымовой проверки сборки (ТЗ §14)."
    ),
) -> None:
    """Просить UTF-8 у консоли до любой команды (ТЗ §11).

    `--version` повешен сюда, а не только на команду `version`: §14 пишет дымовую
    проверку сборки как `--version`, и первый прогон CI упал именно на этом флаге
    (`No such option: --version`). Ради него callback принимает и пустой вызов
    (`invoke_without_command`): без него click требует подкоманду до того, как
    увидит опцию. Голый запуск по-прежнему даёт usage от click — так же было и до
    правки, проверки ниже это и фиксируют.
    """
    _utf8_console()
    if show_version:
        _emit(__version__)
        raise typer.Exit(EXIT_OK)


def _utf8_console() -> None:
    """Кириллица вместо кракозябр: stdout, stderr и stdin в UTF-8 (ТЗ §11, §16).

    `chat` и `ask` делают это внутри `Chat`, а `doctor`, `config` и `version`
    печатают напрямую: в Windows-консоли кириллица иначе уходит в кодовой
    странице OEM, и скринридер читает кракозябры вместо человеческого текста.
    Вызывается из `main`, а не только из callback: Typer отдаёт справку группы
    и ошибки разбора аргументов, не успев вызвать callback команд. stdin тоже
    просим в UTF-8 — иначе пайп с кириллицой читается в OEM, и кракозябры
    оседают в истории и в выгрузке (§6.3).
    """
    from .frontends.cli import use_utf8  # локально: ради doctor не тянуть фроненд

    for stream in (sys.stdout, sys.stderr, sys.stdin):
        use_utf8(stream)


EXIT_OK = 0
EXIT_FAIL = 1
EXIT_CANCELLED = 130
EXIT_PHASE = 64
TCP_PROBE_TIMEOUT_S = 2.0


@dataclass(slots=True)
class Row:
    """Строка отчёта ``doctor``: метка, значение, признак успеха."""

    label: str
    value: str
    ok: bool = True


def _emit(text: str) -> None:
    """Единая точка записи в stdout — вывод плоский, без рамок и цвета (§11)."""
    typer.echo(plain(text))


def _context(provider: str = "") -> tuple[Settings, Translator]:
    settings = load_settings()
    if provider:
        selection = settings.provider.model_copy(update={"active": provider})
        settings = settings.model_copy(update={"provider": selection})
    return settings, translator(settings.ui.locale)


# --- ask --------------------------------------------------------------------


@app.command()
def ask(
    text: str = typer.Argument("", help="Текст запроса; пусто — прочитать из stdin."),
    provider: str = typer.Option("", "--provider", "-p", help="Имя профиля из конфига."),
    model: str = typer.Option("", "--model", "-m", help="Модель вместо значения профиля."),
    no_stream: bool = typer.Option(False, "--no-stream", help="Запросить ответ целиком."),
    speech: str = typer.Option(
        "", "--speech", help="on — говорить самому, off — молчать (ТЗ §11)."
    ),
    speech_backend: str = typer.Option(
        "", "--speech-backend", help="Канал речи: nvda|sapi|speechd|player|log (ТЗ §8, §5)."
    ),
    tools: bool = typer.Option(
        False, "--tools/--no-tools", help="Инструменты §7; в одноразовом запросе выключены."
    ),
    sandbox: str = typer.Option(
        "", "--sandbox", help="Корень песочницы вместо agent.sandbox_root."
    ),
    approve: str = typer.Option(
        "", "--approve", help="Подтверждения: always|writes|never (ТЗ §5)."
    ),
) -> None:
    """Один запрос к активному профилю: ответ в stdout и в истории (ТЗ §6.3, §11)."""
    from .frontends.cli import Chat

    prompt = text.strip() or _read_stdin()
    if not prompt:
        _emit(translator().t("cli.ask_usage"))
        raise typer.Exit(EXIT_FAIL)
    settings, _ = _context(provider)
    wanted = _speech_choice(settings, speech, speech_backend)
    chat = Chat.create(
        settings,
        model=model,
        speech=wanted,
        stream=not no_stream,
        tools=tools,
        sandbox=_sandbox_or_exit(sandbox),
        approve=_approve_or_exit(approve),
    )
    raise typer.Exit(chat.one_shot(prompt))


def _read_stdin() -> str:
    """Запрос из пайпа (``echo ... | chernysh ask``); в TTY — пусто."""
    if sys.stdin is None or sys.stdin.isatty():
        return ""
    return sys.stdin.read().strip()


# --- doctor -----------------------------------------------------------------


@dataclass(slots=True)
class History:
    """Открытая история вместе с тем, что узнали при открытии (§5, §6.3)."""

    store: Sessions | None
    reason: str = ""
    existed: bool = True

    @classmethod
    def open(cls) -> History:
        """Поднять ``data.db``; отсутствие файла — не поломка, а пустота."""
        path = data_db_path()
        existed = path.exists()
        try:
            return cls(Sessions(path), existed=existed)
        except (OSError, sqlite3.Error) as exc:
            return cls(None, reason=str(exc), existed=existed)

    def row(self, tr: Translator) -> Row:
        """Строка отчёта: схема и число записей, либо причина отказа."""
        path = data_db_path()
        store = self.store
        if store is None:
            return Row(
                tr.t("doctor.storage"),
                f"{path} — {tr.t('doctor.storage_fail', reason=self.reason)}",
                False,
            )
        if not self.existed:
            return Row(tr.t("doctor.storage"), f"{path} — {tr.t('doctor.storage_empty')}")
        value = tr.t("doctor.storage_ok", v=store.version, n=store.message_count)
        return Row(tr.t("doctor.storage"), f"{path} — {value}")


@app.command()
def doctor(
    probe_capabilities: bool = typer.Option(
        False, "--probe", help="Принудительная проба возможностей, кэш игнорируется (§5)."
    ),
) -> None:
    """Диагностика: конфиг, CA, keyring, токен, доступность, возможности (§5)."""
    settings, tr = _context()
    history = History.open()
    try:
        rows = asyncio.run(_doctor(settings, tr, probe_capabilities, history))
    finally:
        if history.store is not None:
            history.store.close()
    _emit(tr.t("doctor.title"))
    for row in rows:
        _emit(f"{row.label}: {row.value}")
    raise typer.Exit(EXIT_OK if all(row.ok for row in rows) else EXIT_FAIL)


async def _doctor(
    settings: Settings, tr: Translator, do_probe: bool, history: History
) -> list[Row]:
    rows = [
        Row(tr.t("doctor.version"), __version__),
        _base_row(tr),
        _python_row(tr),
        _config_row(tr),
        _keyring_row(tr),
    ]
    rows.append(_sandbox_row(settings, tr))
    rows.append(_speech_row(settings, tr))
    rows.append(history.row(tr))
    name = settings.active_name()
    try:
        profile = settings.profile(name)
    except KeyError:
        missing = tr.t("config.profile_missing", name=name)
        return [*rows, Row(tr.t("doctor.profile"), missing, False)]
    # кэш пробы живёт в той же базе: сутки из §4.4 должны переживать перезапуск
    cache = SettingCache(history.store) if history.store is not None else None
    registry = ProviderRegistry(settings, cache=cache)
    rows.append(Row(tr.t("doctor.profile"), f"{name} ({profile.kind})"))
    # CA нужен только GigaChat: ngw.devices.sberbank.ru и api.giga.chat идут
    # с корнем Минцифры, которого нет ни в certifi, ни в системном store (ADR-0004)
    rows.append(_ca_row(profile.kind, tr))
    rows.append(Row(tr.t("doctor.model"), profile.model or tr.t("common.unknown")))
    rows.append(Row(tr.t("doctor.base_url"), _base_url(profile)))
    rows.extend(await _connection_rows(registry, name, profile, tr, do_probe))
    rows.append(_cap_cache_row(registry, name, profile, tr))
    await registry.aclose()
    return rows


def _cap_cache_row(
    registry: ProviderRegistry, name: str, profile: ProviderProfile, tr: Translator
) -> Row:
    """Возраст записи пробы — именно её читает `registry.get` при запуске (§4.4).

    Строка не бывает красной: просроченный кэш означает «проба при первом
    запросе», а не поломку.
    """
    key = cache_key(name, profile.model)
    entry = registry.cache.get(key)
    if entry is None:
        return Row(tr.t("doctor.cap_cache"), tr.t("doctor.cap_cache_none", cap=key))
    now = time.time()
    hours = max(0, int((now - entry.stored_at) // 3600))
    if entry.fresh(now, PROBE_TTL_S):
        return Row(tr.t("doctor.cap_cache"), tr.t("doctor.cap_cache_age", h=hours, cap=key))
    return Row(tr.t("doctor.cap_cache"), tr.t("doctor.cap_cache_expired", h=hours, cap=key))


SPEECH_LABEL_KEYS = {
    "nvda": "doctor.backend.nvda",
    "sapi": "doctor.backend.sapi",
    "speechd": "doctor.backend.speechd",
    "player": "doctor.backend.player",
    "log": "doctor.backend.log",
}


def _speech_row(settings: Settings, tr: Translator) -> Row:
    """Кто говорит и каким каналом (§5 требует этой строки в отчёте).

    ``sr`` — речи нет намеренно, это не поломка; краснеет строка только
    когда выбран ``tts``, а бэкенд не поднялся (§8).
    """
    if settings.speech.source == "sr":
        found = screen_reader()
        if found == "nvda" and not nvda_installed():
            # §11 выполняется (молчим, читает терминал), но канала речи у нас нет
            return Row(tr.t("doctor.speech"), tr.t("doctor.sr_nvda_no_client"), False)
        if found:
            label = tr.t(SPEECH_LABEL_KEYS.get(found, "doctor.backend.unknown"), name=found)
            return Row(tr.t("doctor.speech"), tr.t("doctor.sr_found", label=label))
        return Row(tr.t("doctor.speech"), tr.t("doctor.sr_none"))
    if settings.speech.source == "off":
        return Row(tr.t("doctor.speech"), tr.t("doctor.speech_off"))
    try:
        backend = pick_backend(
            override=settings.speech.backend,
            log_path=speech_log_path(),
            rate=settings.speech.rate,
        )
    except BackendUnavailable as exc:
        return Row(tr.t("doctor.speech"), tr.t("doctor.speech_unavailable", reason=str(exc)), False)
    label = tr.t(SPEECH_LABEL_KEYS.get(backend.name, "doctor.backend.unknown"), name=backend.name)
    with contextlib.suppress(Exception):
        backend.close()
    return Row(tr.t("doctor.speech"), tr.t("doctor.speech_channel", label=label))


def _base_row(tr: Translator) -> Row:
    system = f"{platform.system()} {platform.release()} ({platform.machine()})"
    return Row(tr.t("doctor.os"), system)


def _python_row(tr: Translator) -> Row:
    return Row(tr.t("doctor.python"), platform.python_version())


def _config_row(tr: Translator) -> Row:
    path = config_path()
    if path.is_file():
        return Row(tr.t("doctor.config"), str(path))
    return Row(tr.t("doctor.config"), f"{path} — {tr.t('doctor.config_missing')}", True)


def _ca_row(kind: str, tr: Translator) -> Row:
    """Строка про CA. Отсутствие бандла — отказ только для ``gigachat`` (§4.2)."""
    ca, source = resolve_ca_bundle()
    if ca is not None:
        return Row(tr.t("doctor.ca"), f"{ca} — {tr.t(source)}")
    if kind == "gigachat":
        return Row(tr.t("doctor.ca"), tr.t("doctor.ca_missing"), False)
    return Row(tr.t("doctor.ca"), f"{tr.t('doctor.ca_system')} ({tr.t('common.skipped')})")


def _keyring_row(tr: Translator) -> Row:
    ok = keyring_available()
    return Row(
        tr.t("doctor.keyring"),
        tr.t("doctor.keyring_ok") if ok else tr.t("doctor.keyring_missing"),
        ok,
    )


def _sandbox_row(settings: Settings, tr: Translator) -> Row:
    sandbox = Path(settings.agent.sandbox_root).expanduser()
    ok = verify_paths_writable(sandbox)
    value = tr.t("doctor.sandbox_ok") if ok else tr.t("doctor.sandbox_fail", path=str(sandbox))
    return Row(tr.t("doctor.sandbox"), value, ok)


def _base_url(profile: ProviderProfile) -> str:
    return profile.base_url or GIGACHAT_API_BASE


async def _connection_rows(
    registry: ProviderRegistry,
    name: str,
    profile: ProviderProfile,
    tr: Translator,
    do_probe: bool,
) -> list[Row]:
    url = _base_url(profile)
    reachable = await _tcp_reachable(url)
    rows = [
        Row(
            tr.t("doctor.reachable"),
            tr.t("doctor.reachable_ok") if reachable else tr.t("doctor.reachable_fail", url=url),
            reachable,
        )
    ]
    if not reachable:
        return rows
    secret = get_secret(name, registry.settings)
    if profile.kind == "gigachat" and not secret:
        hint = tr.t("secret.set_hint", profile=name)
        return [*rows, Row(tr.t("doctor.token"), tr.t("doctor.token_missing", reason=hint), False)]
    client = registry.get(name)
    rows.extend(await _auth_rows(client, profile, tr))
    if do_probe:
        rows.append(await _probe_row(client, profile, tr, registry.cache))
    return rows


async def _auth_rows(client: LLMProvider, profile: ProviderProfile, tr: Translator) -> list[Row]:
    ttl = getattr(client, "token_ttl", None)
    getter = getattr(client, "access_token", None)
    if not callable(getter):
        return await _models_row(client, tr)
    try:
        await getter()
    except ProviderError as err:
        reason = tr.t("doctor.token_missing", reason=spoken_for(err, tr))
        return [Row(tr.t("doctor.token"), reason, False)]
    remaining = int(ttl()) if callable(ttl) else 0
    rows = [Row(tr.t("doctor.token"), tr.t("doctor.token_ok", n=remaining))]
    balance = getattr(client, "balance", None)
    if callable(balance):
        try:
            total = await balance()
        except ProviderError:
            # 403 на `/balance` при живом токене и работающих /models и чате —
            # это недоступность эндпоинта на тарифе, а не отказ в доступе (ADR-0025)
            rows.append(Row(tr.t("doctor.balance"), tr.t("doctor.balance_unavailable"), False))
        else:
            if total is not None:
                rows.append(Row(tr.t("doctor.balance"), tr.t("doctor.balance_value", n=total)))
    return rows


async def _models_row(client: LLMProvider, tr: Translator) -> list[Row]:
    try:
        models = await client.models()
    except ProviderError as err:
        return [Row(tr.t("doctor.models"), spoken_for(err, tr), False)]
    if not models:
        return [Row(tr.t("doctor.models"), tr.t("doctor.models_none"), True)]
    return [Row(tr.t("doctor.models"), tr.t("doctor.models_count", n=len(models)))]


async def _probe_row(
    client: LLMProvider, profile: ProviderProfile, tr: Translator, cache: CapabilitiesCache
) -> Row:
    """Принудительная проба (``--probe``): кэш игнорируется, но результат обновляется (§4.4)."""
    result: ProbeResult = await probe(client, model=profile.model, force=True, cache=cache)
    caps = result.capabilities
    value = ", ".join(
        tr.t("doctor.cap_line", name=name, value=_yes_no(flag, tr))
        for name, flag in _cap_flags(caps)
    )
    if not result.ok and result.error is not None:
        value = f"{value} — {tr.t('doctor.probe_failed', reason=spoken_for(result.error, tr))}"
    return Row(tr.t("doctor.capabilities"), value, result.ok)


def _cap_flags(caps: Any) -> Sequence[tuple[str, bool]]:
    return [
        ("stream", caps.stream),
        ("tools", caps.tools),
        ("json_schema", caps.json_schema),
        ("token_count", caps.token_count),
        ("reasoning", caps.reasoning),
        ("files", caps.files),
    ]


def _yes_no(flag: bool, tr: Translator) -> str:
    return tr.t("common.yes") if flag else tr.t("common.no")


async def _tcp_reachable(url: str) -> bool:
    """TCP-коннект на 2 с — «сервер вообще поднят» (§5, для локальных профилей)."""
    try:
        parsed = httpx.URL(url)
    except ValueError:
        return False
    host = parsed.host
    if not host:
        return False
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        async with asyncio.timeout(TCP_PROBE_TIMEOUT_S):
            _reader, writer = await asyncio.open_connection(host, port)
    except (OSError, TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()
    return True


# --- config -----------------------------------------------------------------


@config_cmd.command("show")
def config_show() -> None:
    """Показать профили. Секреты не печатаются (§1.2.5)."""
    settings, tr = _context()
    _emit(f"{tr.t('config.path')}: {settings.loaded_from or config_path()}")
    _emit(f"{tr.t('config.active')}: {settings.active_name()}")
    _emit(f"{tr.t('config.providers')}:")
    for name, profile in settings.providers.items():
        has_secret = bool(get_secret(name, settings))
        state = tr.t("common.yes") if has_secret else tr.t("config.masked")
        _emit(
            f"  {name}: {profile.kind} | {profile.model or '-'} | "
            f"{profile.base_url or '-'} | key={state}"
        )


@config_cmd.command("init")
def config_init(
    force: bool = typer.Option(False, "--force", help="Перезаписать существующий файл."),
) -> None:
    """Создать config.toml из шаблона."""
    path, created = init_config(force=force)
    _emit(f"{config_path()} {'ok' if created else 'exists'} -> {path}")


@config_cmd.command("set-key")
def config_set_key(
    profile: str = typer.Option("", "--profile", "-p", help="Имя профиля из конфига."),
) -> None:
    """Записать секрет в keyring без эха и без истории (ТЗ §5)."""
    settings, tr = _context()
    name = profile or settings.active_name()
    value = getpass.getpass(tr.t("secret.prompt")).strip()
    if not value:
        _emit(tr.t("secret.not_saved"))
        raise typer.Exit(EXIT_FAIL)
    if not set_secret(name, value):
        _emit(tr.t("secret.not_saved"))
        raise typer.Exit(EXIT_FAIL)
    _emit(tr.t("secret.saved", name=f"chernysh:{name}"))


# --- команды будущих фаз -----------------------------------------------------


def _phase_hint(phase: str, tr: Translator) -> None:
    _emit(f"{tr.t('cli.error_prefix')}{phase}")
    raise typer.Exit(EXIT_PHASE)


@app.command()
def chat(
    provider: str = typer.Option("", "--provider", "-p", help="Имя профиля из конфига."),
    speech: str = typer.Option(
        "", "--speech", help="on — говорить самому, off — молчать (ТЗ §11)."
    ),
    speech_backend: str = typer.Option(
        "", "--speech-backend", help="Канал речи: nvda|sapi|speechd|player|log (ТЗ §8, §5)."
    ),
    tools: bool = typer.Option(
        True, "--tools/--no-tools", help="Инструменты §7; по умолчанию включены."
    ),
    sandbox: str = typer.Option(
        "", "--sandbox", help="Корень песочницы вместо agent.sandbox_root."
    ),
    approve: str = typer.Option(
        "", "--approve", help="Подтверждения: always|writes|never (ТЗ §5)."
    ),
) -> None:
    """Интерактивный line-mode диалог (ТЗ §11): печать по предложениям."""
    from .frontends.cli import Chat

    settings, _ = _context(provider)
    wanted = _speech_choice(settings, speech, speech_backend)
    chat_session = Chat.create(
        settings,
        speech=wanted,
        tools=tools,
        sandbox=_sandbox_or_exit(sandbox),
        approve=_approve_or_exit(approve),
    )
    raise typer.Exit(chat_session.run())


#: допустимые значения `agent.approve` (ТЗ §5)
_APPROVE_MODES = frozenset({"always", "writes", "never"})


def _sandbox_or_exit(raw: str) -> str:
    """Проверить ``--sandbox`` до сборки чата: опечатка не должна творить файлы."""
    if not raw:
        return ""
    path = Path(raw).expanduser()
    if not path.is_dir():
        _emit(translator().t("cli.no_sandbox", path=raw))
        raise typer.Exit(EXIT_FAIL)
    return str(path)


def _approve_or_exit(raw: str) -> str:
    """Проверить ``--approve``: неверное значение — сразу ошибка, не молчаливый режим."""
    value = raw.strip().lower()
    if value and value not in _APPROVE_MODES:
        _emit(translator().t("cli.need_approve", value=raw))
        raise typer.Exit(EXIT_FAIL)
    return value


def _speech_choice(settings: Settings, speech: str, speech_backend: str) -> bool | None:
    """Свести ``--speech`` и ``--speech-backend`` к флагу речи для ``Chat``.

    Имя канала из таблицы §8 пишется в ``speech.backend`` (ADR-0011) и само по
    себе значит «говори»: иначе флаг был бы бездействующим при дефолтном
    ``speech.source = "sr"``. Явный ``--speech off`` всё же побеждает.
    """
    wanted = {"on": True, "off": False}.get(speech.strip().lower())
    backend = speech_backend.strip().lower()
    if backend:
        settings.speech.backend = backend
        if wanted is None:
            wanted = True
    return wanted


@app.command()
def web(
    host: str = typer.Option(
        "127.0.0.1", "--host", help="Адрес окна; по умолчанию только эта машина (ТЗ §10)."
    ),
    port: int = typer.Option(8765, "--port", help="Порт окна (ТЗ §10)."),
    open_browser: bool = typer.Option(
        False, "--open", help="Открыть браузер после старта (ТЗ §15)."
    ),
    provider: str = typer.Option("", "--provider", "-p", help="Имя профиля из конфига."),
    tools: bool = typer.Option(
        True, "--tools/--no-tools", help="Инструменты §7; по умолчанию включены."
    ),
    sandbox: str = typer.Option(
        "", "--sandbox", help="Корень песочницы вместо agent.sandbox_root (ТЗ §5)."
    ),
    approve: str = typer.Option(
        "", "--approve", help="Подтверждения: always|writes|never (ТЗ §5)."
    ),
) -> None:
    """Основной интерфейс — окно в браузере (ТЗ §10, Ф3)."""
    from .frontends.web import MissingWebExtra, WebApp, serve

    settings, tr = _context(provider)
    app = WebApp.create(
        settings,
        tools=tools,
        sandbox=_sandbox_or_exit(sandbox),
        approve=_approve_or_exit(approve),
    )
    url = f"http://{host}:{port}/"
    _emit(tr.t("web.url", url=url))
    if open_browser:
        import webbrowser

        webbrowser.open(url)
    try:
        serve(app, host=host, port=port)
    except MissingWebExtra:
        # без extra `web` окно не поднимается, но chat и ask живы (§17.6)
        _emit(f"{tr.t('cli.error_prefix')}{tr.t('web.missing')}")
        raise typer.Exit(EXIT_FAIL) from None


@app.command()
def tui() -> None:
    """Textual-интерфейс — фаза Ф1/Ф4 (ТЗ §12)."""
    _phase_hint("tui — фаза Ф4", translator())


@app.command()
def version() -> None:
    """Версия приложения (для PyInstaller smoke-теста, ТЗ §14)."""
    _emit(__version__)


def main() -> None:
    """Точка входа ``python -m chernysh``; код выхода ставит ``typer.Exit``."""
    _utf8_console()
    # справку группы typer печатает до callback — цвет нормализуем здесь (§11)
    quiet_color_env()
    app()


if __name__ == "__main__":
    raise SystemExit(main())
