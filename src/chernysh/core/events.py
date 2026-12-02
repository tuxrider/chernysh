"""Контракт событий, шина и проекция стрима (ТЗ §3, §4).

Ядро публикует плоские события; фронтенды подписываются и не запрашивают
состояние напрямую. ``spoken`` для ошибок формируется здесь через ``i18n`` —
фронтенд его не сочиняет (ТЗ §3, правило после таблицы событий).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..i18n import Translator
from .provider import (
    Delta,
    Finish,
    ProviderError,
    ProviderEvent,
    Reasoning,
    ToolCallEvent,
    Usage,
    utc_now,
)

EventType = Literal[
    "status",
    "delta",
    "sentence",
    "reasoning",
    "tool_call",
    "tool_result",
    "approval_request",
    "approval_result",
    "usage",
    "error",
    "done",
    "explain",
]

StateName = Literal["connecting", "generating", "idle", "cancelled"]

#: границы предложений для грубого подсчёта в Ф0; настоящий chunker — §8.1 (Ф1)
SENTENCE_ENDS = ".!?…"


class Event(BaseModel):
    """Плоское событие (ТЗ §3).

    Attributes:
        schema_version: версия контракта, всегда 1 в v1.
        seq: монотонный номер, выданный шиной.
        ts: ISO-8601 UTC.
        session_id: идентификатор диалога.
        type: тип события.
        payload: поля из таблицы §3.
    """

    schema_version: int = 1
    seq: int = 0
    ts: str = ""
    session_id: str = ""
    type: EventType
    payload: dict[str, Any] = Field(default_factory=dict)


class StreamState(BaseModel):
    """Счётчики одного стрима для полей события ``done``."""

    started_ms: int = 0
    now_ms: int = 0
    chars: int = 0
    model: str = ""
    sentences: int = 0
    finish_reason: str = "stop"
    chunks: list[str] = Field(default_factory=list)

    def tally(self, text: str) -> None:
        """Учесть пришедшую дельту в длине, числе предложений и буфере."""
        if not text:
            return
        self.chars += len(text)
        self.sentences += sum(1 for ch in text if ch in SENTENCE_ENDS)
        self.chunks.append(text)

    @property
    def text(self) -> str:
        """Весь накопленный текст ответа — для частичного сохранения при отмене."""
        return "".join(self.chunks)


def spoken_for(err: ProviderError, tr: Translator, *, attempt: int = 1, total: int = 3) -> str:
    """Базовая фраза §4.5 плюс не более одного уточнения адаптера.

    Args:
        err: ошибка провайдера.
        tr: переводчик активной локали.
        attempt: номер попытки для фраз про ретраи.
        total: всего попыток.

    Returns:
        Готовую к озвучке строку без технического мусора.
    """
    params: dict[str, Any] = dict(err.params)
    if err.code == "rate_limit":
        params.setdefault("n", int(err.retry_in_s or 1))
    if err.i18n_key == "error.server.spoken":
        params.setdefault("n", attempt)
        params.setdefault("total", total)
    text = tr.t(err.i18n_key, **params)
    hint = tr.phrase(err.hint_key or "", **params) if err.hint_key else ""
    return f"{text} {hint}".strip() if hint else text


def error_payload(
    err: ProviderError, tr: Translator, *, attempt: int = 1, total: int = 3
) -> dict[str, Any]:
    """Поля события ``error`` (ТЗ §3): ``code``/``message``/``retry_in``/``spoken``."""
    return {
        "code": err.code,
        "message": err.detail or err.i18n_key,
        "retry_in": err.retry_in_s,
        "spoken": spoken_for(err, tr, attempt=attempt, total=total),
    }


class EventBus:
    """``asyncio.Queue``-шина. Приоритеты речи (ТЗ §8) — не здесь, а в ``a11y`` (Ф1)."""

    def __init__(self) -> None:
        self._seq = 0
        self._subscribers: list[asyncio.Queue[Event]] = []
        self._history: list[Event] = []

    @property
    def last_seq(self) -> int:
        return self._seq

    def subscribe(self, maxsize: int = 0) -> asyncio.Queue[Event]:
        """Вернуть очередь подписчика; события придут в порядке ``seq``."""
        queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=maxsize)
        self._subscribers.append(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Event]) -> None:
        """Отписать подписчика (закрытие вкладки web, выход CLI)."""
        if queue in self._subscribers:
            self._subscribers.remove(queue)

    async def emit(
        self,
        type_: EventType,
        session_id: str,
        **payload: Any,
    ) -> Event:
        """Опубликовать событие по типу и полям."""
        return await self.publish(
            Event(ts=utc_now(), session_id=session_id, type=type_, payload=payload)
        )

    async def publish(self, event: Event) -> Event:
        """Выдать ``seq``/``ts``, разослать подписчикам, сохранить в историю."""
        self._seq += 1
        stamped = event.model_copy(update={"seq": self._seq, "ts": event.ts or utc_now()})
        self._history.append(stamped)
        for queue in list(self._subscribers):
            await queue.put(stamped)
        return stamped

    def history(self) -> list[Event]:
        return list(self._history)

    def types(self) -> list[str]:
        """Последовательность типов — для контрактного теста (ТЗ §14)."""
        return [event.type for event in self._history]


class StreamProjector:
    """Превращает ``ProviderEvent`` одного адаптера в общие ``Event`` (ТЗ §4).

    Маппинг не знает о протоколе: GigaChat и OpenAI-совместимый провайдер
    проходят через один и тот же проектор, что и проверяет контрактный тест.
    """

    def __init__(
        self,
        bus: EventBus,
        *,
        session_id: str,
        tr: Translator,
        model: str = "",
        clock: Callable[[], int] | None = None,
    ) -> None:
        self.bus = bus
        self.session_id = session_id
        self.tr = tr
        self._clock = clock if clock is not None else _monotonic_ms
        self.state = StreamState(model=model, started_ms=self._clock())
        self.state.now_ms = self.state.started_ms

    @property
    def text(self) -> str:
        return self.state.text

    async def status(self, state: StateName) -> Event:
        return await self.bus.emit("status", self.session_id, state=state)

    async def provider(self, event: ProviderEvent) -> Event | None:
        """Опубликовать событие провайдера; ``None`` — если маппинга нет."""
        mapped = self.map(event)
        if mapped is None:
            return None
        type_, payload = mapped
        return await self.bus.emit(type_, self.session_id, **payload)

    def map(self, event: ProviderEvent) -> tuple[EventType, dict[str, Any]] | None:
        """Чистая функция: ``ProviderEvent`` → ``(type, payload)`` (ТЗ §3, §4)."""
        self.state.now_ms = self._clock()
        if isinstance(event, Delta):
            self.state.tally(event.text)
            return "delta", {"text": event.text}
        if isinstance(event, Reasoning):
            return "reasoning", {"text": event.text, "source": event.source}
        if isinstance(event, ToolCallEvent):
            return "tool_call", {
                "step": 0,
                "name": event.call.name,
                "args": event.call.arguments,
                "call_id": event.call.id,
            }
        if isinstance(event, Usage):
            return "usage", {
                "prompt": event.prompt,
                "completion": event.completion,
                "total": event.total,
                "model": self.state.model,
                "estimated": event.estimated,
            }
        if isinstance(event, Finish):
            self.state.finish_reason = event.reason
            return "done", self._done_payload(event.reason)
        return None

    async def error(self, err: ProviderError, *, attempt: int = 1, total: int = 3) -> Event:
        return await self.bus.emit(
            "error", self.session_id, **error_payload(err, self.tr, attempt=attempt, total=total)
        )

    async def done(self, reason: str = "stop") -> Event:
        """Завершение без события ``finish`` (отмена, выход за лимит шагов)."""
        self.state.finish_reason = reason
        return await self.bus.emit("done", self.session_id, **self._done_payload(reason))

    def _done_payload(self, reason: str) -> dict[str, Any]:
        return {
            "sentences": self.state.sentences,
            "elapsed_ms": self.state.now_ms - self.state.started_ms,
            "finish_reason": reason,
        }


def _monotonic_ms() -> int:
    return int(time.monotonic() * 1000)


__all__ = [
    "SENTENCE_ENDS",
    "Event",
    "EventBus",
    "EventType",
    "StateName",
    "StreamProjector",
    "StreamState",
    "error_payload",
    "spoken_for",
]
