"""Озвученная деградация профиля (ТЗ §4.4, ADR-0013): событие `notice`.

Сеть — заглушка с заранее известными `Capabilities` и кэшем проб, как у
настоящего реестра (ADR-0012). Проверяется, что фраза одна, звучит один раз за
сессию, не порождает лишних запросов и не мешает ответу: замечание о
возможностях — не реплика ассистента (§3), а без кэша проб оно не говорят вовсе.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from io import StringIO
from pathlib import Path
from typing import Any, cast

from chernysh.a11y.announce import Announcer, EventSpeaker
from chernysh.a11y.backends.log import LogBackend
from chernysh.a11y.chunker import Chunker
from chernysh.core.agent import Agent
from chernysh.core.capabilities import CachedCapabilities, MemoryCache, cache_key
from chernysh.core.events import EventBus
from chernysh.core.provider import Capabilities, ChatRequest, Delta, Finish, Message
from chernysh.core.registry import ProviderRegistry
from chernysh.core.session import Sessions
from chernysh.core.tools import default_tools
from chernysh.core.tools.base import ToolContext
from chernysh.core.tools.runtime import ToolRuntime
from chernysh.frontends.cli import Chat
from chernysh.i18n import translator
from tests.helpers import run
from tests.test_agent import _StubRegistry
from tests.test_cli_chat import QuietObserver, make_settings

RU = "ru"
MODEL = "m"
TR = translator(RU)
#: реестр без кэша проб: верифицировать возможности нечем → замечания нет
NO_CACHE = cast(MemoryCache, object())


class CapsProvider:
    """Провайдер с фиксированными возможностями и одним коротким ответом."""

    kind = "openai"
    name = "local"
    default_model = MODEL

    def __init__(self, caps: Capabilities) -> None:
        self.caps = caps
        self.events: list[Any] = [Delta(text="Готово"), Finish()]
        self.calls = 0

    async def capabilities(self) -> Capabilities:
        return self.caps

    async def models(self) -> list[str]:
        return [MODEL]

    def chat(self, req: ChatRequest) -> AsyncIterator[Any]:
        self.calls += 1
        return self._stream()

    async def _stream(self) -> AsyncIterator[Any]:
        for event in self.events:
            yield event

    async def count_tokens(self, messages: list[Message]) -> int | None:
        return None

    async def aclose(self) -> None:
        return None


class CapsRegistry(_StubRegistry):
    """Реестр с кэшем проб — как настоящий :class:`ProviderRegistry` (ADR-0012)."""

    def __init__(self, provider: Any, cache: MemoryCache | None = None) -> None:
        super().__init__(provider)
        self.active_name = provider.name
        self.cache: MemoryCache | None = (
            None if cache is NO_CACHE else MemoryCache() if cache is None else cache
        )


def weak_caps() -> Capabilities:
    """Возможности типичной локальной модели: стрим есть, инструментов нет."""
    return Capabilities(stream=True, tools=False, json_schema=False, token_count=False)


def full_caps() -> Capabilities:
    """Профиль, о котором нечего сообщать (§4.4)."""
    return Capabilities(stream=True, tools=True, json_schema=True, token_count=True)


def fresh_cache(caps: Capabilities) -> MemoryCache:
    """Кэш со свежим результатом пробы: повторная проба не нужна (ADR-0012)."""
    cache = MemoryCache()
    cache.set(
        cache_key("local", MODEL), CachedCapabilities(capabilities=caps, stored_at=time.time())
    )
    return cache


def make_agent(
    tmp_path: Path, provider: Any, *, cache: MemoryCache | object | None = None
) -> tuple[Agent, EventBus, Sessions, Any]:
    """Агент с шиной и реестром, у которого есть (или нет) кэш проб."""
    bus = EventBus()
    store = Sessions(tmp_path / "data.db")
    registry = CapsRegistry(provider, cast("MemoryCache | None", cache))
    agent = Agent(
        store,
        cast(ProviderRegistry, registry),
        tr=TR,
        splitter=Chunker(),
        bus=bus,
    )
    # инструменты подключены: проба имеет смысл (§4.4) — как в `chernysh chat`
    agent.runtime = ToolRuntime(default_tools(TR), ToolContext(sandbox=tmp_path, tr=TR))
    return agent, bus, store, provider


def notices(bus: EventBus) -> list[Any]:
    """События `notice` из журнала шины."""
    return [event for event in bus.history() if event.type == "notice"]


def test_degradation_is_announced_once(tmp_path: Path) -> None:
    # Arrange: модель без инструментов и без счётчика токенов
    agent, bus, _, provider = make_agent(tmp_path, CapsProvider(weak_caps()))

    # Act: два хода подряд
    run(agent.ask("d1", "привет"))
    after_first = provider.calls
    run(agent.ask("d1", "ещё"))

    # Assert: одна фраза на сессию, все отсутствующие возможности в ней (§4.4);
    # второй ход не стал пробовать снова — только основной запрос
    rows = notices(bus)
    assert len(rows) == 1
    assert provider.calls == after_first + 1
    text = str(rows[0].payload["text"])
    assert TR.t("cap.degraded.tools") in text
    assert TR.t("cap.degraded.token_count") in text
    assert ";" in text


def test_probe_runs_once_and_is_cached(tmp_path: Path) -> None:
    # Arrange: кэш пуст — первый ход обязан его заполнить (§4.4 «один раз»)
    cache = MemoryCache()
    provider = CapsProvider(weak_caps())
    agent, _, _, _ = make_agent(tmp_path, provider, cache=cache)

    # Act
    run(agent.ask("d1", "привет"))
    probed = cache.get(cache_key("local", MODEL))
    run(agent.ask("d1", "ещё"))

    # Assert: проба записана, второй ход её перечитывает, а не повторяет
    assert probed is not None and probed.capabilities.tools is False
    assert cache.get(cache_key("local", MODEL)) is not None


def test_full_capabilities_say_nothing(tmp_path: Path) -> None:
    # Arrange: всё есть, и это уже известно кэшу — сообщать не о чем (§4.4)
    caps = full_caps()
    agent, bus, _, _ = make_agent(tmp_path, CapsProvider(caps), cache=fresh_cache(caps))

    # Act
    run(agent.ask("d1", "привет"))

    # Assert
    assert notices(bus) == []


def test_fresh_cache_silences_the_probe_but_not_the_notice(tmp_path: Path) -> None:
    # Arrange: свежий результат пробы лежит в кэше, а адаптер сам объявляет лишнее
    provider = CapsProvider(Capabilities(stream=True, tools=True, json_schema=True))
    agent, bus, _, _ = make_agent(tmp_path, provider, cache=fresh_cache(weak_caps()))

    # Act
    run(agent.ask("d1", "привет"))

    # Assert: пробного запроса не было (§4.4 «один раз на профиль+модель»),
    # сказано то, что знает кэш: он умнее объявления адаптера
    assert provider.calls == 1
    assert len(notices(bus)) == 1
    assert TR.t("cap.degraded.tools") in str(notices(bus)[0].payload["text"])


def test_registry_without_cache_stays_silent(tmp_path: Path) -> None:
    # Arrange: реестр без кэша проб ничего не верифицировал (§4.4) — не выдумываем
    agent, bus, _, _ = make_agent(tmp_path, CapsProvider(weak_caps()), cache=NO_CACHE)

    # Act
    run(agent.ask("d1", "привет"))

    # Assert
    assert notices(bus) == []


def test_probe_skipped_without_tools(tmp_path: Path) -> None:
    # Arrange: `chernysh ask` без инструментов — проба ничего не меняет (§4.4)
    provider = CapsProvider(weak_caps())
    agent, bus, _, _ = make_agent(tmp_path, provider)
    agent.runtime = None

    # Act
    run(agent.ask("d1", "привет"))

    # Assert: ни пробного запроса, ни замечания (§4.4 — проба платит запросом)
    assert provider.calls == 1
    assert notices(bus) == []


def test_notice_is_recorded_in_the_dialog(tmp_path: Path) -> None:
    # Arrange: §6.3 — озвученное остаётся в диалоге, иначе F9 его не найдёт
    agent, _, store, _ = make_agent(tmp_path, CapsProvider(weak_caps()))

    # Act
    run(agent.ask("d1", "привет"))
    rows = store.events("d1")

    # Assert: в `events`, но не в `messages` — замечание не должно уходить в промпт
    assert "notice" in [str(row["type"]) for row in rows]
    assert "notice" not in [entry.kind for entry in store.entries("d1")]


def test_speaker_puts_the_notice_in_the_trail(tmp_path: Path) -> None:
    # Arrange: речь — как у остальных служебных событий, вне панели (§3)
    log = LogBackend(tmp_path / "speech.log")
    announcer = Announcer(log, tr=TR)
    speaker = EventSpeaker(announcer, tr=TR)
    agent, bus, _, _ = make_agent(tmp_path, CapsProvider(weak_caps()))

    # Act
    run(agent.ask("d1", "привет"))
    for event in notices(bus):
        speaker.submit(event)
    announcer.drain()

    # Assert
    assert TR.t("cap.degraded.tools") in log.path.read_text(encoding="utf-8")


def test_cli_prints_notice_as_a_status_line(tmp_path: Path) -> None:
    # Arrange: §11 — в stdout реплика и статус; notice не «Ассистент:»
    store = Sessions(tmp_path / "data.db")
    agent = Agent(
        store,
        cast(ProviderRegistry, CapsRegistry(CapsProvider(weak_caps()))),
        tr=TR,
        splitter=Chunker(),
    )
    out = StringIO()
    chat = Chat(
        agent=agent,
        sessions=store,
        settings=make_settings(),
        tr=TR,
        out=out,
        announcer=None,
        reader=lambda prompt: "выйти",
        escape=lambda: QuietObserver(),
        history=tmp_path / "history",
        export_dir=tmp_path / "exports",
    )

    # Act
    chat.enable_tools(sandbox=tmp_path)
    run(chat.handle("привет"))

    # Assert: фраза напечатана отдельной строкой без префикса ответа
    lines = [line for line in out.getvalue().splitlines() if line.strip()]
    notice = TR.t("cap.degraded.tools")
    flagged = [line for line in lines if notice in line]
    assert flagged, lines
    # замечание — отдельная строка без префикса ответа: это не реплика модели (§3)
    assert all(not line.startswith(TR.t("cli.answer")) for line in flagged)
    assert TR.t("cli.answer") + "Готово" in out.getvalue()
