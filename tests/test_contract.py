"""Контрактный тест: один сценарий на двух провайдерах — одна последовательность (ТЗ §14).

Это главная проверка правила «ядро не знает о протоколе» (§17.12): если после
правки адаптера последовательности ``Event`` расходятся, видно здесь, а не на
приёмке П-1.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest

from chernysh.core.events import Event, EventBus, StreamProjector, error_payload
from chernysh.core.gigachat import GigaChatProvider
from chernysh.core.openai_compat import OpenAICompatProvider
from chernysh.core.provider import ProviderError
from chernysh.i18n import Translator
from tests.helpers import (
    GREETING,
    chat_error,
    collect,
    request_with_tool,
    sse_response,
    sse_text,
    types,
    user_request,
)

Giga = Callable[..., GigaChatProvider]
OpenAI = Callable[..., OpenAICompatProvider]


def project(provider: GigaChatProvider | OpenAICompatProvider, tr: Translator) -> list[str]:
    """Прогнать стрим через общий проектор и вернуть типы событий."""
    bus = EventBus()
    projector = StreamProjector(bus, session_id="s1", tr=tr, model="m")

    async def _go() -> None:
        async for event in provider.chat(user_request()):
            await projector.provider(event)

    asyncio.run(_go())
    return bus.types()


def test_text_scenario_produces_identical_events(
    make_gigachat: Giga, make_openai: OpenAI, tr: Translator
) -> None:
    # Arrange
    giga = make_gigachat([sse_response(sse_text("gigachat_v2_text"))], protocol="v2")
    openai = make_openai([sse_response(sse_text("openai_text"))])

    # Act
    giga_events = project(giga, tr)
    openai_events = project(openai, tr)

    # Assert: один и тот же сценарий даёт одну и ту же последовательность (§3)
    assert giga_events == openai_events
    assert giga_events == ["delta", "delta", "usage", "done"]


def test_text_survives_both_protocols(make_gigachat: Giga, make_openai: OpenAI) -> None:
    # Arrange
    giga = make_gigachat([sse_response(sse_text("gigachat_v2_text"))], protocol="v2")
    openai = make_openai([sse_response(sse_text("openai_text"))])

    # Act
    giga_text = "".join(event.text for event in collect(giga) if event.type == "delta")
    openai_text = "".join(
        event.text for event in collect(openai, user_request(model="m")) if event.type == "delta"
    )

    # Assert
    assert giga_text == openai_text == GREETING


def test_tool_scenario_produces_identical_events(make_gigachat: Giga, make_openai: OpenAI) -> None:
    # Arrange
    giga = make_gigachat([sse_response(sse_text("gigachat_v2_tools"))], protocol="v2")
    openai = make_openai([sse_response(sse_text("openai_tools_fragments"))], supports=["tools"])

    # Act
    giga_events = types(collect(giga, request_with_tool()))
    openai_events = types(collect(openai, request_with_tool()))

    # Assert: usage → tool_call → finish в обоих протоколах (§6.1)
    assert giga_events == openai_events == ["usage", "tool_call", "finish"]


def test_same_http_failure_gives_same_event_payload(
    make_gigachat: Giga, make_openai: OpenAI, tr: Translator
) -> None:
    # Arrange
    giga = make_gigachat([chat_error(401), chat_error(401)], protocol="v1")
    openai = make_openai([chat_error(401)])

    # Act
    giga_error = capture(giga)
    openai_error = capture(openai)

    # Assert: код и базовая фраза совпадают; адаптер вправе добавить одно
    # уточнение — это разрешено §4.5, golden-тесты сверяют базовую часть
    giga_payload = error_payload(giga_error, tr)
    openai_payload = error_payload(openai_error, tr)
    assert giga_payload["code"] == openai_payload["code"] == "auth"
    assert giga_payload["retry_in"] == openai_payload["retry_in"]
    base = tr.t("error.auth.spoken")
    assert giga_payload["spoken"] == base
    assert openai_payload["spoken"].startswith(base)


def test_reasoning_event_is_marked_provider(make_openai: OpenAI, tr: Translator) -> None:
    # Arrange: рассуждения провайдера не должны притворяться моими шагами (§3)
    body = (
        'data: {"choices":[{"index":0,"delta":{"reasoning_content":"Думаю"}}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{"content":"Привет."},'
        '"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
    )
    provider = make_openai([sse_response(body)])
    bus = EventBus()
    projector = StreamProjector(bus, session_id="s1", tr=tr, model="m")

    # Act
    async def _go() -> None:
        async for event in provider.chat(user_request(model="m")):
            await projector.provider(event)

    asyncio.run(_go())

    # Assert
    reasoning = next(event for event in bus.history() if event.type == "reasoning")
    assert reasoning.payload == {"text": "Думаю", "source": "provider"}


def test_done_event_reports_sentences_and_reason(make_gigachat: Giga, tr: Translator) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v2_text"))], protocol="v2")

    # Act
    events = project_events(provider, tr)

    # Assert
    done = next(event for event in events if event.type == "done")
    assert done.payload["sentences"] == 2
    assert done.payload["finish_reason"] == "stop"
    assert "elapsed_ms" in done.payload


def capture(provider: GigaChatProvider | OpenAICompatProvider) -> ProviderError:
    """Вытащить ProviderError из стрима — для сравнения payloads."""
    with pytest.raises(ProviderError) as info:
        collect(provider)
    return info.value


def project_events(
    provider: GigaChatProvider | OpenAICompatProvider, tr: Translator
) -> list[Event]:
    """Полная история событий проектора (не только типы)."""
    bus = EventBus()
    projector = StreamProjector(bus, session_id="s1", tr=tr, model="m")

    async def _go() -> None:
        async for event in provider.chat(user_request()):
            await projector.provider(event)

    asyncio.run(_go())
    return bus.history()
