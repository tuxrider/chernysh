"""Цикл агента (ТЗ §6.1–§6.3): лента событий, записи, отмена, explain.

Сеть не трогаем: вместо провайдера — заглушка из готовой ленты ``ProviderEvent``,
вместо реестра — его одноэлементная подделка. Проверки только про порядок шагов
и про то, что в базе и в шине оказывается именно то, что обещает ТЗ.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import pytest

from chernysh.a11y.chunker import Chunker
from chernysh.config import ProviderProfile
from chernysh.core.agent import EXPLAIN_MAX_TOKENS, Agent, Turn
from chernysh.core.events import EventBus
from chernysh.core.provider import (
    Capabilities,
    ChatRequest,
    Delta,
    Finish,
    Message,
    ProviderError,
    ToolCall,
    ToolCallEvent,
    Usage,
)
from chernysh.core.registry import ProviderRegistry
from chernysh.core.session import KIND_CANCELLED, Sessions
from tests.helpers import run


class StubProvider:
    """Провайдер из заранее заданной ленты; помнит пришедшие запросы."""

    kind = "openai"
    name = "stub"

    def __init__(
        self,
        events: list[Any],
        *,
        tokens: int | None = None,
        error: ProviderError | None = None,
        pause_after: int = 0,
        script: list[list[Any]] | None = None,
        tools: bool = False,
    ) -> None:
        """Args:
        events: лента событий провайдера.
        tokens: что вернёт ``count_tokens`` (``None`` — провайдер не считает).
        error: бросить эту ошибку вместо стрима.
        pause_after: после стольких событий зависнуть (тест отмены).
        script: ленты по числу запросов — для циклов с инструментами (§6.1);
            последней лентой отвечаем и дальше, чтобы не ловить `IndexError`.
        tools: что скажет ``capabilities`` про поддержку инструментов (§4.4).
        """
        self.events = events
        self.tokens = tokens
        self.error = error
        self.pause_after = pause_after
        self.script = list(script or [])
        self.tools = tools
        self.requests: list[ChatRequest] = []
        self.closed = False

    async def capabilities(self) -> Capabilities:
        return Capabilities(stream=True, token_count=self.tokens is not None, tools=self.tools)

    async def models(self) -> list[str]:
        return ["m"]

    def chat(self, req: ChatRequest) -> AsyncIterator[Any]:
        self.requests.append(req)
        return self._stream()

    async def _stream(self) -> AsyncIterator[Any]:
        if self.error is not None:
            raise self.error
        if self.script:
            batch = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        else:
            batch = self.events
        for index, event in enumerate(batch, start=1):
            yield event
            if index == self.pause_after:
                await asyncio.sleep(30)

    async def count_tokens(self, messages: list[Message]) -> int | None:
        return self.tokens

    async def aclose(self) -> None:
        self.closed = True


class _StubRegistry:
    """Реестр из одного провайдера: профили и переключение здесь не проверяются."""

    def __init__(self, provider: StubProvider) -> None:
        self._provider = provider
        self._profile = ProviderProfile(kind="openai", model="m")

    def profile(self, name: str | None = None) -> ProviderProfile:
        return self._profile

    def get(self, name: str | None = None) -> StubProvider:
        return self._provider

    def select(self, name: str) -> StubProvider:
        return self._provider

    def forget(self, name: str | None = None) -> None:
        return None

    async def aclose(self) -> None:
        await self._provider.aclose()


@pytest.fixture
def sessions(tmp_path: Path) -> Sessions:
    return Sessions(tmp_path / "data.db")


def build(
    sessions: Sessions,
    events: list[Any],
    *,
    bus: EventBus | None = None,
    agent_kw: dict[str, Any] | None = None,
    **provider_kw: Any,
) -> tuple[Agent, StubProvider]:
    """Собрать агента на заглушке с настоящим чанкером (так же делает CLI)."""
    provider = StubProvider(events, **provider_kw)
    agent = Agent(
        sessions,
        cast(ProviderRegistry, _StubRegistry(provider)),
        bus=bus or EventBus(),
        splitter=Chunker(),
        **(agent_kw or {}),
    )
    return agent, provider


def statuses(bus: EventBus) -> list[str]:
    return [str(e.payload["state"]) for e in bus.history() if e.type == "status"]


def test_ask_returns_turn_and_saves_both_messages(sessions: Sessions) -> None:
    # Arrange
    agent, _ = build(
        sessions,
        [Delta(text="Привет. Мир"), Usage(prompt=11, completion=7, total=18), Finish()],
    )

    # Act
    turn = run(agent.ask("s1", "здравствуй"))

    # Assert
    assert isinstance(turn, Turn)
    assert turn.text == "Привет. Мир"
    assert turn.finish_reason == "stop"
    assert turn.ok
    rows = sessions.entries("s1")
    assert [row.role for row in rows] == ["user", "assistant"]
    assert rows[1].tokens_in == 11 and rows[1].tokens_out == 7


def test_ask_moves_through_statuses_and_ends_idle(sessions: Sessions) -> None:
    # Arrange
    bus = EventBus()
    agent, _ = build(sessions, [Delta(text="Раз. Два"), Finish()], bus=bus)

    # Act
    run(agent.ask("s1", "вопрос"))

    # Assert: connecting → generating → idle (§3), done перед последним status
    assert statuses(bus) == ["connecting", "generating", "idle"]
    types = bus.types()
    assert types[types.index("done") + 1 :] == ["status"]
    assert types.count("sentence") == 2


def test_sentences_come_from_chunker_not_punctuation(sessions: Sessions) -> None:
    # Arrange: «г.» — сокращение, резать по его точке нельзя (§8.1)
    agent, _ = build(sessions, [Delta(text="Ответ. В г. Москваweather"), Finish()])

    # Act
    run(agent.ask("s1", "вопрос"))

    # Assert
    sentences = [e.payload["text"] for e in agent.bus.history() if e.type == "sentence"]
    assert sentences == ["Ответ.", "В г. Москваweather"]
    done = next(e for e in agent.bus.history() if e.type == "done")
    assert done.payload["sentences"] == 2


def test_system_prompt_goes_first_and_is_stored(sessions: Sessions) -> None:
    # Arrange
    agent, provider = build(sessions, [Finish()])

    # Act
    run(agent.ask("s1", "привет"))

    # Assert: system первым (§6.1.1) и сохранён в диалоге (§6.3)
    request = provider.requests[0]
    assert request.messages[0].role == "system"
    assert request.messages[0].content == agent.tr.t("agent.system")
    assert sessions.get("s1").system_prompt == request.messages[0].content
    assert sessions.get("s1").model == "m"


def test_title_comes_from_first_question(sessions: Sessions) -> None:
    # Act
    agent, _ = build(sessions, [Finish()])
    run(agent.ask("s1", "как собрать проект?"))

    # Assert
    assert sessions.get("s1").title == "как собрать проект?"


def test_history_window_is_limited(sessions: Sessions) -> None:
    # Arrange: 40 реплик, в запрос должно попасть не больше окна + system
    for i in range(40):
        sessions.append("s1", "user", f"вопрос {i}")
    agent, provider = build(sessions, [Finish()], agent_kw={"window": 20})

    # Act
    run(agent.ask("s1", "последний"))

    # Assert
    request = provider.requests[0]
    assert len(request.messages) <= 21
    assert request.messages[-1].content == "последний"
    assert request.messages[0].role == "system"


def test_trim_uses_provider_token_count(sessions: Sessions) -> None:
    # Arrange: провайдер заявляет перебор — история урезается, вопрос остаётся
    for i in range(10):
        sessions.append("s1", "user", f"реплика {i}")
    agent, provider = build(sessions, [Finish()], tokens=10_000)

    # Act
    run(agent.ask("s1", "текущий"))

    # Assert
    request = provider.requests[0]
    assert len(request.messages) == 2
    assert request.messages[-1].content == "текущий"


def test_without_token_count_assessment_is_enough(sessions: Sessions) -> None:
    # Arrange: провайдер не считает токены (§4) — окно держит оценка ``len//4``
    for index in range(30):
        sessions.append("s1", "user", f"реплика {index} " * 20)
    agent, provider = build(sessions, [Delta(text="Есть ответ."), Finish()], tokens=None)

    # Act
    turn = run(agent.ask("s1", "текущий"))

    # Assert: запрос собран и записан без единого обращения к счётчику
    assert turn.text == "Есть ответ."
    assert sessions.entries("s1")[-1].role == "assistant"
    assert len(provider.requests[0].messages) <= 21


def test_empty_answer_is_not_stored(sessions: Sessions) -> None:
    # Arrange: модель молчала (пустой стрим) — в диалоге не появляется пустая реплика
    agent, _ = build(sessions, [Finish()])

    # Act
    turn = run(agent.ask("s1", "вопрос"))

    # Assert: пустой текст — на совести фронтенда («Модель не вернула текста.»)
    assert turn.text == ""
    assert [row.role for row in sessions.entries("s1")] == ["user"]


def test_turn_events_are_recorded_without_deltas(sessions: Sessions) -> None:
    # Arrange
    agent, _ = build(sessions, [Delta(text="Готово."), Finish()])

    # Act
    run(agent.ask("s1", "сделай"))

    # Assert: дельты восстановимы из sentence (§6.3)
    recorded = {row["type"] for row in sessions.events("s1")}
    assert {"status", "sentence", "done"} <= recorded
    assert "delta" not in recorded


def test_cancel_keeps_partial_answer_marked(sessions: Sessions) -> None:
    # Arrange: после первой дельты стрим зависает
    bus = EventBus()
    agent, _ = build(
        sessions, [Delta(text="Начало ответа."), Delta(text=" продолжение")], bus=bus, pause_after=1
    )

    async def _flow() -> None:
        task = asyncio.create_task(agent.ask("s1", "дай текст"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    # Act
    run(_flow())

    # Assert: черновик с пометкой и done{cancelled} (§6.1)
    rows = sessions.entries("s1")
    assert rows[-1].kind == KIND_CANCELLED
    assert rows[-1].content == "Начало ответа."
    done = [e for e in bus.history() if e.type == "done"][-1]
    assert done.payload["finish_reason"] == "cancelled"
    assert "cancelled" in statuses(bus)


def test_provider_error_is_published_with_spoken_and_raised(sessions: Sessions) -> None:
    # Arrange
    bus = EventBus()
    agent, _ = build(
        sessions, [], bus=bus, error=ProviderError("auth", status=401, i18n_key="error.auth.spoken")
    )

    # Act / Assert
    with pytest.raises(ProviderError):
        run(agent.ask("s1", "привет"))
    event = next(e for e in bus.history() if e.type == "error")
    assert event.payload["code"] == "auth"
    assert event.payload["spoken"] == agent.tr.t("error.auth.spoken")
    assert statuses(bus)[-1] == "idle"


def test_tool_call_is_not_faked_as_done(sessions: Sessions) -> None:
    # Arrange: инструменты — Ф2; притворяться выполненным запрещено (§6.2)
    call = ToolCallEvent(call=ToolCall(id="c1", name="read_file", arguments={"path": "x"}))
    bus = EventBus()
    agent, _ = build(sessions, [call, Finish()], bus=bus)

    # Act
    turn = run(agent.ask("s1", "прочитай файл"))

    # Assert
    assert not turn.ok
    event = next(e for e in bus.history() if e.type == "error")
    assert event.payload["code"] == "internal"
    assert event.payload["spoken"] == agent.tr.t("agent.tools_unsupported")


def test_explain_answers_into_work_panel(sessions: Sessions) -> None:
    # Arrange: сначала обычный ход, потом F9
    agent, provider = build(sessions, [Delta(text="Вывод."), Finish()])
    run(agent.ask("s1", "почему так?"))

    # Act
    turn = run(agent.explain("s1"))

    # Assert: отдельный промпт, короткий лимит, не реплика диалога (§6.2, §3)
    request = provider.requests[-1]
    assert request.max_tokens == EXPLAIN_MAX_TOKENS
    assert request.messages[-1] == Message(role="user", content=agent.tr.t("agent.explain"))
    assert turn.text == "Вывод."
    assert [row.role for row in sessions.entries("s1")] == ["user", "assistant"]
    explain = next(e for e in agent.bus.history() if e.type == "explain")
    assert explain.payload["text"] == "Вывод."


def test_second_request_sees_previous_answer(sessions: Sessions) -> None:
    # Arrange
    agent, provider = build(sessions, [Delta(text="Первый ответ."), Finish()])
    run(agent.ask("s1", "раз"))

    # Act
    run(agent.ask("s1", "два"))

    # Assert: история из базы, а не из памяти процесса
    second = provider.requests[1].messages
    assert [row.content for row in second] == [
        agent.tr.t("agent.system"),
        "раз",
        "Первый ответ.",
        "два",
    ]


class CountingBrokenStub(StubProvider):
    """Провайдер, у которого `/tokens/count` отказывает, а чат жив (§6.1.1)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.counter_calls = 0

    async def count_tokens(self, messages: list[Message]) -> int | None:
        self.counter_calls += 1
        raise ProviderError("auth", i18n_key="error.forbidden.spoken", status=403)


def broken_counter(sessions: Sessions, events: list[Any]) -> tuple[Agent, CountingBrokenStub]:
    """Так же собирает CLI, только счётчик токенов здесь умеет отказывать."""
    provider = CountingBrokenStub(events, tokens=10_000)
    agent = Agent(
        sessions,
        cast(ProviderRegistry, _StubRegistry(provider)),
        bus=EventBus(),
        splitter=Chunker(),
    )
    return agent, provider


def test_broken_token_counter_does_not_kill_the_turn(sessions: Sessions) -> None:
    """Замер 2026-12-04: на этой машине `/tokens/count` отвечает 403 от nginx.

    Счётчик вспомогательный (§6.1.1): из-за него ход не имеет права падать —
    агент уходит на оценку `len//4` (§4.3) и перестаёт его звать.
    """
    # Arrange
    for index in range(10):
        sessions.append("s1", "user", f"реплика {index}")
    agent, provider = broken_counter(sessions, [Delta(text="Есть ответ."), Finish()])

    # Act
    turn = run(agent.ask("s1", "текущий"))

    # Assert
    assert turn.text == "Есть ответ."
    assert turn.error is None
    assert agent._count_dead is True
    assert provider.counter_calls == 1


def test_token_counter_is_asked_once_per_dialog(sessions: Sessions) -> None:
    # Arrange: второй ход не должен снова биться в отказавший эндпоинт
    agent, provider = broken_counter(sessions, [Finish(), Finish()])

    # Act
    run(agent.ask("s1", "раз"))
    run(agent.ask("s1", "два"))

    # Assert
    assert provider.counter_calls == 1
