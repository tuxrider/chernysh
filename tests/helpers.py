"""Помощники тестов Ф0: скриптованный HTTP-сервер, фикстуры SSE, сбор событий.

Async-тесты идут через :func:`run` (``asyncio.run``), а не через
``pytest-asyncio``: новая зависимость потребовала бы ADR (ТЗ §17.2).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from chernysh.config import ProviderProfile
from chernysh.core.provider import ChatRequest, Message, ProviderEvent, ToolSpec

FIXTURES = Path(__file__).parent / "fixtures" / "sse"
GIGACHAT_SECRET = "Y2xpZW50OnNlY3JldA=="  # base64 «client:secret» — тестовый
T0 = 1_700_000_000.0
GREETING = "Привет. Как дела?"


def run(coroutine: Any) -> Any:
    """Запустить корутину в sync-тесте (AAA: «Act» одной строкой)."""
    import asyncio

    return asyncio.run(coroutine)


def collect(provider: Any, req: ChatRequest | None = None) -> list[ProviderEvent]:
    """Собрать все события провайдера в список."""
    request = req or user_request()

    async def _drain() -> list[ProviderEvent]:
        return [event async for event in provider.chat(request)]

    return run(_drain())


def types(events: list[ProviderEvent]) -> list[str]:
    """Последовательность типов событий — для сравнения протоколов (§14)."""
    return [event.type for event in events]


def text_of(events: list[ProviderEvent]) -> str:
    """Склейка всех дельт — «что увидел пользователь»."""
    return "".join(event.text for event in events if event.type == "delta")


def user_request(
    text: str = "Привет", *, stream: bool = True, model: str = "GigaChat-2"
) -> ChatRequest:
    """Минимальный запрос: одно сообщение пользователя."""
    return ChatRequest(
        model=model,
        messages=[Message(role="user", content=text)],
        stream=stream,
        max_tokens=64,
    )


def weather_tool() -> ToolSpec:
    """Фиктивный инструмент для проверки сериализации в оба протокола."""
    return ToolSpec(
        name="get_weather",
        description="Погода",
        parameters={"type": "object", "properties": {"city": {"type": "string"}}},
    )


def request_with_tool() -> ChatRequest:
    """Запрос с одним инструментом."""
    return user_request().model_copy(update={"tools": [weather_tool()]})


def request_with_tool_result() -> ChatRequest:
    """Запрос, где модель уже вызвала инструмент и получила результат."""
    return user_request().model_copy(
        update={
            "messages": [
                Message(role="user", content="Погода?"),
                Message(
                    role="tool",
                    content='{"temp": 12}',
                    function_name="get_weather",
                    tool_call_id="call-1",
                ),
            ]
        }
    )


def request_with_schema() -> ChatRequest:
    """Запрос со строгим JSON-схемным ответом."""
    return user_request().model_copy(update={"response_schema": {"type": "object"}})


def sse_text(name: str) -> str:
    """Тело SSE-фикстуры по имени файла без расширения."""
    return (FIXTURES / f"{name}.txt").read_text(encoding="utf-8")


def sse_response(text: str, *, status: int = 200) -> httpx.Response:
    """Ответ с ``text/event-stream`` — как у реального сервера."""
    return httpx.Response(
        status, text=text, headers={"content-type": "text/event-stream; charset=utf-8"}
    )


def json_response(payload: Any, *, status: int = 200) -> httpx.Response:
    """Ответ с ``application/json``: не-потоковый режим и ошибки."""
    return httpx.Response(status, json=payload, headers={"content-type": "application/json"})


def chat_error(status: int, message: str = "boom") -> httpx.Response:
    """Ошибка чата в формате GigaChat (``{status, message}``, ТЗ §4.1)."""
    return json_response({"status": status, "message": message}, status=status)


def error_with_retry_after(status: int, seconds: int) -> httpx.Response:
    """Ошибка с заголовком ``Retry-After`` — проверять, что пауза взята из него."""
    return httpx.Response(
        status,
        json={"status": status, "message": "Too many requests"},
        headers={"content-type": "application/json", "Retry-After": str(seconds)},
    )


def openai_error(status: int, message: str = "boom", code: str = "") -> httpx.Response:
    """Ошибка в формате OpenAI: ``{error:{message,type,code}}`` (ТЗ §4.3)."""
    error: dict[str, Any] = {"message": message, "type": "invalid_request_error"}
    if code:
        error["code"] = code
    return json_response({"error": error}, status=status)


@dataclass(slots=True)
class FakeClock:
    """Подменный источник времени — тесты refresh (ТЗ §14)."""

    now: float = T0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@dataclass(slots=True)
class RecordingSleeper:
    """Паузы ретраев записываются, а не спятся: тесты остаются мгновенными."""

    delays: list[float] = field(default_factory=list)

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


class ScriptedServer:
    """Транспорт с очередью ответов и записью запросов.

    ``/oauth`` обслуживается отдельно (``token``, ``token_status``), остальные
    пути берут следующий ответ из ``responses``.

    ``repeat_last`` — после очереди отдавать последний ответ ещё сколько угодно
    раз: пригодилось для пробы возможностей (§4.4), которая приходит одна и не
    должна ломать каждый тест, где важен только основной запрос.
    """

    def __init__(
        self,
        responses: Iterable[httpx.Response],
        *,
        token: dict[str, Any] | None = None,
        token_status: int = 200,
        repeat_last: bool = False,
    ) -> None:
        self._responses = list(responses)
        self.repeat_last = repeat_last
        self._last: httpx.Response | None = None
        self.token = token if token is not None else default_token()
        self.token_status = token_status
        self.token_calls = 0
        self.requests: list[httpx.Request] = []
        self.json_bodies: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("/oauth"):
            self.token_calls += 1
            return httpx.Response(self.token_status, json=self.token)
        if self._responses:
            response = self._responses.pop(0)
            self._last = response
        elif self.repeat_last and self._last is not None:
            response = self._last
        else:
            raise AssertionError("ScriptedServer: ответов больше нет, а запрос пришёл")
        self._record_body(request)
        return response

    def _record_body(self, request: httpx.Request) -> None:
        """Сохранить JSON тела запроса — для проверок сериализации протоколов."""
        raw = request.read()
        parsed = _loads(raw)
        if parsed:
            self.json_bodies.append(parsed)

    def chat_paths(self) -> list[str]:
        """Пути запросов чата, без авторизации."""
        return [
            request.url.path for request in self.requests if not request.url.path.endswith("/oauth")
        ]

    @property
    def last_body(self) -> dict[str, Any]:
        return self.json_bodies[-1] if self.json_bodies else {}

    @property
    def transport(self) -> httpx.AsyncBaseTransport:
        return httpx.MockTransport(self)


def default_token(*, ttl_s: float = 1800.0) -> dict[str, Any]:
    """Ответ OAuth: токен, истекающий через ``ttl_s`` секунд (секунды, api.yml)."""
    return {"access_token": "tok-1", "expires_at": int(T0 + ttl_s)}


def gigachat_profile(**overrides: Any) -> ProviderProfile:
    """Профиль GigaChat поверх тестового адреса."""
    values: dict[str, Any] = {
        "kind": "gigachat",
        "model": "GigaChat-2",
        "base_url": "https://api.test",
    }
    values.update(overrides)
    return ProviderProfile(**values)


def openai_profile(**overrides: Any) -> ProviderProfile:
    """Профиль OpenAI-совместимого сервера (Ollama-подобный адрес)."""
    values: dict[str, Any] = {
        "kind": "openai",
        "model": "qwen2.5:14b",
        "base_url": "http://127.0.0.1:11434/v1",
        "timeout_s": 180.0,
    }
    values.update(overrides)
    return ProviderProfile(**values)


def make_provider(
    cls: type,
    *,
    name: str,
    profile: ProviderProfile,
    responses: list[httpx.Response],
    secret: str = "",
    clock: FakeClock,
    sleeper: RecordingSleeper,
    token: dict[str, Any] | None = None,
    token_status: int = 200,
) -> Any:
    """Собрать адаптер поверх скриптованного транспорта (общая часть фикстур)."""
    server = ScriptedServer(responses, token=token, token_status=token_status)
    client = httpx.AsyncClient(
        base_url=profile.base_url or "https://api.test", transport=server.transport
    )
    provider = cls(
        name=name,
        profile=profile,
        secret=secret,
        client=client,
        clock=clock,
        sleeper=sleeper,
        rng=lambda: 0.0,
    )
    provider.server = server  # type: ignore[attr-defined] - доступ только в тестах
    return provider


def _loads(raw: bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


__all__ = [
    "FIXTURES",
    "GIGACHAT_SECRET",
    "GREETING",
    "T0",
    "FakeClock",
    "RecordingSleeper",
    "ScriptedServer",
    "chat_error",
    "collect",
    "default_token",
    "error_with_retry_after",
    "gigachat_profile",
    "json_response",
    "make_provider",
    "openai_error",
    "openai_profile",
    "request_with_schema",
    "request_with_tool",
    "request_with_tool_result",
    "run",
    "sse_response",
    "sse_text",
    "text_of",
    "types",
    "user_request",
    "weather_tool",
]
