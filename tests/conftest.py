"""Фикстуры pytest (ТЗ §14). Общие помощники — в ``tests/helpers.py``."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from chernysh.core.gigachat import GigaChatProvider
from chernysh.core.openai_compat import OpenAICompatProvider
from chernysh.i18n import Translator, translator
from tests.helpers import (
    GIGACHAT_SECRET,
    FakeClock,
    RecordingSleeper,
    gigachat_profile,
    make_provider,
    openai_profile,
)


@pytest.fixture
def clock() -> FakeClock:
    """Настенные часы, которые тест двигает вручную (ТЗ §14 «таймер подменяется»)."""
    return FakeClock()


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Убрать переменные окружения приложения: тесты не зависят от машины (§14).

    Приоритет env над конфигом (ТЗ §5) проверяется явно, значит фоновые
    GIGACHAT_* / OPENAI_* / CHERNYSH_* из окружения разработчика недопустимы.
    """
    prefixes = ("CHERNYSH_", "GIGACHAT_", "OPENAI_")
    for name in list(os.environ):
        if name.startswith(prefixes):
            monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def fixed_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Известная ширина и никакой краски: иначе тест зависит от терминала (§14).

    Без `COLUMNS` `rich` берёт ширину консоли, а `FORCE_COLOR` (даже `=0`) для
    него — разрешение печатать ANSI. В раскрашенной таблице на 80 колонках typer
    вырезает имена опций, и проверка текста `--help` живёт или падает в
    зависимости от окна, из которого запущен pytest.
    """
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.delenv("FORCE_COLOR", raising=False)


@pytest.fixture
def sleeper() -> RecordingSleeper:
    """Записывает паузы ретраев вместо сна."""
    return RecordingSleeper()


@pytest.fixture
def tr() -> Translator:
    """Русская локаль: golden-строки (§8.2) и озвучка ошибок (§4.5)."""
    return translator("ru")


@pytest.fixture
def make_gigachat(clock: FakeClock, sleeper: RecordingSleeper) -> Callable[..., GigaChatProvider]:
    """Фабрика GigaChat-провайдера над скриптованным сервером.

    ``make_gigachat([sse_response(...)], protocol="v2", secret="...")``.
    """

    def _make(
        responses: list[httpx.Response],
        *,
        secret: str = GIGACHAT_SECRET,
        token: dict[str, Any] | None = None,
        token_status: int = 200,
        **profile_overrides: Any,
    ) -> GigaChatProvider:
        provider = make_provider(
            GigaChatProvider,
            name="gigachat",
            profile=gigachat_profile(**profile_overrides),
            responses=responses,
            secret=secret,
            clock=clock,
            sleeper=sleeper,
            token=token,
            token_status=token_status,
        )
        assert isinstance(provider, GigaChatProvider)
        return provider

    return _make


@pytest.fixture
def make_openai(clock: FakeClock, sleeper: RecordingSleeper) -> Callable[..., OpenAICompatProvider]:
    """Фабрика OpenAI-совместимого провайдера (локальный сервер, ключ по умолчанию пуст)."""

    def _make(
        responses: list[httpx.Response],
        *,
        secret: str = "",
        **profile_overrides: Any,
    ) -> OpenAICompatProvider:
        provider = make_provider(
            OpenAICompatProvider,
            name="local",
            profile=openai_profile(**profile_overrides),
            responses=responses,
            secret=secret,
            clock=clock,
            sleeper=sleeper,
        )
        assert isinstance(provider, OpenAICompatProvider)
        return provider

    return _make
