"""GigaChat: OAuth, запас на refresh, 401, повторы (ТЗ §4.2, §14).

Протокол в тестах задан явно (``protocol="v1"``): автовыбор для ``GigaChat-2*``
отдаёт приоритет v2 (§4.2), а здесь проверяется поведение запроса, не протокола.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx
import pytest

from chernysh.core.gigachat import TOKEN_REFRESH_MARGIN_S, GigaChatProvider
from chernysh.core.provider import ProviderError
from tests.helpers import (
    T0,
    FakeClock,
    RecordingSleeper,
    chat_error,
    collect,
    default_token,
    error_with_retry_after,
    sse_response,
    sse_text,
    text_of,
    user_request,
)

Giga = Callable[..., GigaChatProvider]
GREETING = "Привет. Как дела?"


def stream() -> httpx.Response:
    """Один успешный SSE-ответ v1 (свежий объект на каждый вызов)."""
    return sse_response(sse_text("gigachat_v1_text"))


def test_token_is_requested_once_per_stream(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([stream()], protocol="v1")

    # Act
    collect(provider)

    # Assert
    assert provider.server.token_calls == 1


def test_token_is_cached_between_requests(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([stream(), stream()], protocol="v1")

    # Act
    collect(provider)
    collect(provider)

    # Assert
    assert provider.server.token_calls == 1


def test_token_is_not_refreshed_while_margin_remains(make_gigachat: Giga, clock: FakeClock) -> None:
    # Arrange: токен живёт 1800 с, запас 300 с (§4.2)
    provider = make_gigachat([stream(), stream()], protocol="v1", token=default_token(ttl_s=1800))
    collect(provider)

    # Act
    clock.advance(1800.0 - TOKEN_REFRESH_MARGIN_S - 1)
    collect(provider)

    # Assert
    assert provider.server.token_calls == 1


def test_token_is_refreshed_when_margin_is_exhausted(make_gigachat: Giga, clock: FakeClock) -> None:
    # Arrange
    provider = make_gigachat([stream(), stream()], protocol="v1", token=default_token(ttl_s=1800))
    collect(provider)
    clock.advance(1800.0 - TOKEN_REFRESH_MARGIN_S + 1)

    # Act
    collect(provider)

    # Assert
    assert provider.server.token_calls == 2


def test_401_refreshes_token_and_repeats_request_once(make_gigachat: Giga) -> None:
    # Arrange: чат отверг токен (приёмка §13 шаг 8)
    provider = make_gigachat([chat_error(401), stream()], protocol="v1")

    # Act
    events = collect(provider)

    # Assert: пользователь видит ответ, а не ошибку
    assert text_of(events) == GREETING
    assert provider.server.token_calls == 2
    assert provider.server.chat_paths() == ["/v1/chat/completions", "/v1/chat/completions"]


def test_second_401_raises_auth_error_without_loop(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([chat_error(401), chat_error(401)], protocol="v1")

    # Act / Assert: ровно один повтор после принудительного refresh (§4.2)
    with pytest.raises(ProviderError) as info:
        collect(provider)
    assert info.value.code == "auth"
    assert provider.server.chat_paths() == ["/v1/chat/completions", "/v1/chat/completions"]


def test_concurrent_requests_share_single_flight(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([stream(), stream()], protocol="v1")

    async def _both() -> None:
        await asyncio.gather(_drain(provider), _drain(provider))

    # Act
    asyncio.run(_both())

    # Assert: /oauth тронут один раз (§4.2)
    assert provider.server.token_calls == 1


@pytest.mark.parametrize(
    ("ttl", "scale", "label"),
    [(600, 1, "seconds"), (600, 1000, "milliseconds")],
    ids=["seconds", "milliseconds"],
)
def test_expires_at_accepts_both_units(
    make_gigachat: Giga, ttl: int, scale: int, label: str
) -> None:
    # Arrange: api.yml даёт и секунды, и миллисекунды (ADR-0001)
    provider = make_gigachat(
        [stream()],
        protocol="v1",
        token={"access_token": "t", "expires_at": int((T0 + ttl) * scale)},
    )

    # Act
    collect(provider)
    state = provider.token_state()

    # Assert
    assert state is not None
    assert state.expires_at_s == pytest.approx(T0 + ttl, abs=1), label


def test_rate_limit_waits_retry_after_value(make_gigachat: Giga, sleeper: RecordingSleeper) -> None:
    # Arrange
    provider = make_gigachat([error_with_retry_after(429, 12), stream()], protocol="v1")

    # Act
    events = collect(provider)

    # Assert: пауза взята из заголовка, а не из экспоненты (§4.2)
    assert text_of(events) == GREETING
    assert sleeper.delays == [12.0]


def test_rate_limit_gives_up_after_three_retries(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([error_with_retry_after(429, 1) for _ in range(4)], protocol="v1")

    # Act / Assert: максимум 3 повтора (§4.2) — всего 4 запроса
    with pytest.raises(ProviderError) as info:
        collect(provider)
    assert info.value.code == "rate_limit"
    assert len(provider.server.chat_paths()) == 4


def test_server_errors_retry_twice(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([chat_error(503), chat_error(503), stream()], protocol="v1")

    # Act
    events = collect(provider)

    # Assert: две попытки на 5xx, на третьей успех (§4.2)
    assert text_of(events) == GREETING
    assert len(provider.server.chat_paths()) == 3


def test_validation_error_is_not_retried(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([chat_error(422)], protocol="v1")

    # Act / Assert
    with pytest.raises(ProviderError) as info:
        collect(provider)
    assert info.value.code == "validation"
    assert provider.server.chat_paths() == ["/v1/chat/completions"]


def test_oauth_failure_stops_before_chat(make_gigachat: Giga) -> None:
    # Arrange: эндпоинт авторизации отдаёт 401
    provider = make_gigachat(
        [stream()], protocol="v1", token={"message": "Unauthorized"}, token_status=401
    )

    # Act / Assert
    with pytest.raises(ProviderError) as info:
        collect(provider)
    assert info.value.code == "auth"
    assert provider.server.chat_paths() == []


async def _drain(provider: GigaChatProvider) -> str:
    parts = [event async for event in provider.chat(user_request())]
    return "".join(event.text for event in parts if event.type == "delta")
