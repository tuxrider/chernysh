"""Контракт событий, шина и проекция стрима (ТЗ §3, §4).

Ядро публикует плоские события; фронтенды подписываются и не запрашивают
состояние напрямую. ``spoken`` для ошибок формируется здесь через ``i18n`` —
фронтенд его не сочиняет (ТЗ §3, правило после таблицы событий).

Стрим режется на предложения через :class:`SentenceSplitter` — протокол, а не
импорт ``a11y``: ядро не знает про речь (ТЗ §2, ADR-0008).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Callable
from typing import Any, Literal, Protocol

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
    "notice",
]

StateName = Literal["connecting", "generating", "idle", "cancelled"]

#: пауза стрима, после которой буфер чанкера сбрасывается (ТЗ §8.1)
PAUSE_S = 0.5


class SentenceSplitter(Protocol):
    """то, что ядро ждёт от ``a11y/chunker.py`` (ТЗ §2: ``core`` не импортирует ``a11y``).

    Реальная реализация — ``chernysh.a11y.chunker.Chunker``; протокол нужен, чтобы
    ядро резало стрим на предложения, не зная ни о скринридерах, ни о речи.
    """

    def push(self, text: str) -> list[str]:
        """Добавить дельту, вернуть готовые предложения."""
        ...

    def expire(self, *, now: float | None = None) -> list[str]:
        """Сбросить буфер из-за паузы стрима (ТЗ §8.1, последний пункт)."""
        ...

    def flush(self) -> list[str]:
        """Отдать всё, что осталось в буфере, при конце стрима."""
        ...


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


class PunctuationSplitter:
    """Запасная резка по «.!?…» — счёт предложений, пока не подключён chunker.

    Это тот же грубый подсчёт, что был в Ф0: он режет «г.» и «3.14». Нужен лишь
    для того, чтобы число ``sentences`` в ``done`` оставалось честным, когда
    проектор запускают без настоящего чанкера (контрактные тесты, Ф0-сценарии).
    """

    ends = ".!?…"

    def __init__(self) -> None:
        self._buf = ""

    def push(self, text: str) -> list[str]:
        """Добавить дельту; отдать всё, что кончилось знаком конца предложения."""
        self._buf += text
        out: list[str] = []
        start = 0
        for i, ch in enumerate(self._buf):
            if ch in self.ends:
                out.append(self._buf[start : i + 1].strip())
                start = i + 1
        self._buf = self._buf[start:]
        return [s for s in out if s]

    def expire(self, *, now: float | None = None) -> list[str]:
        return []

    def flush(self) -> list[str]:
        rest, self._buf = self._buf, ""
        return [rest.strip()] if rest.strip() else []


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
        """Учесть пришедшую дельту в длине и буфере.

        Предложения считает проектор через :class:`SentenceSplitter`: счёт одних
        знаков препинания режет «г.» и «3.14» пополам (ТЗ §8.1).
        """
        if not text:
            return
        self.chars += len(text)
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
        splitter: SentenceSplitter | None = None,
        pause_s: float = PAUSE_S,
    ) -> None:
        self.bus = bus
        self.session_id = session_id
        self.tr = tr
        self.splitter: SentenceSplitter = (
            splitter if splitter is not None else PunctuationSplitter()
        )
        #: публиковать ли ``sentence``; без настоящего чанкера резка грубая и событий нет
        self.emits_sentences = splitter is not None
        self.pause_s = pause_s
        self._clock = clock if clock is not None else _monotonic_ms
        self.state = StreamState(model=model, started_ms=self._clock())
        self.state.now_ms = self.state.started_ms

    @property
    def text(self) -> str:
        return self.state.text

    async def status(self, state: StateName) -> Event:
        return await self.bus.emit("status", self.session_id, state=state)

    async def provider(self, event: ProviderEvent) -> Event | None:
        """Опубликовать событие провайдера и всё, что из него нарезалось.

        Returns:
            Событие стрима (``delta``/``usage``/…), либо ``None`` — если маппинга нет.
        """
        if isinstance(event, Finish):
            # хвост буфера — последнее предложение; считать до ``done``, чтобы счёт совпал
            await self._tally(self.splitter.flush())
        mapped = self.map(event)
        if isinstance(event, Delta):
            await self._tally(self.splitter.push(event.text))
        if mapped is None:
            return None
        type_, payload = mapped
        return await self.bus.emit(type_, self.session_id, **payload)

    async def sentence(self, text: str) -> Event:
        """Одно готовое предложение (§3): индекс с 1, один на весь стрим."""
        self.state.sentences += 1
        return await self.bus.emit(
            "sentence", self.session_id, text=text, index=self.state.sentences
        )

    async def _tally(self, texts: list[str]) -> None:
        """Учесть готовые предложения и, если можно, отдать их фронтендам.

        Событие ``sentence`` — текст, отданный скринридеру (§3). Публиковать его
        при запасной пунктуационной резке нельзя: она режет «г.» и «3.14» пополам,
        а контракт Ф0 записан именно без таких событий. Число в ``done`` честное в
        обоих случаях.
        """
        for text in texts:
            if self.emits_sentences:
                await self.sentence(text)
            else:
                self.state.sentences += 1

    def pending(self) -> list[str]:
        """Что чанкер отдаёт на паузе стрима (§8.1)."""
        return self.splitter.expire()

    async def consume(self, stream: AsyncIterator[ProviderEvent]) -> None:
        """Прогнать стрим провайдера через проектор, ловя паузы (§8.1).

        Насос-задача (ADR-0008): читает ``stream`` в очередь, а проектор ждёт из
        неё не дольше :attr:`pause_s`. Пауза стрима — модель думает, сеть молчит —
        повод отдать буфер чанкера, иначе тот договорится до конца стрима, и
        скринридер замолчит дольше полусекунды.

        Args:
            stream: ``provider.chat(...)`` — асинхронный итератор событий.
        """
        queue: asyncio.Queue[ProviderEvent | None] = asyncio.Queue(maxsize=1)

        async def pump() -> None:
            try:
                async for event in stream:
                    await queue.put(event)
            finally:
                await queue.put(None)

        task = asyncio.create_task(pump())
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=self.pause_s)
                except TimeoutError:
                    await self._tally(self.pending())
                    continue
                if item is None:
                    return
                await self.provider(item)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def map(self, event: ProviderEvent) -> tuple[EventType, dict[str, Any]] | None:
        """Чистая функция: ``ProviderEvent`` → ``(type, payload)`` (ТЗ §3, §4)."""
        self.state.now_ms = self._clock()
        if isinstance(event, Delta):
            self.state.tally(event.text)
            return "delta", {"text": event.text}
        if isinstance(event, Reasoning):
            return "reasoning", {"text": event.text, "source": event.source}
        if isinstance(event, ToolCallEvent):
            # §3: событие `tool_call` живёт в шине один раз — его шлёт цикл агента,
            # где настоящий `step`. Отсюда только фрагмент стрима (§4.3): дубль
            # озвучивался бы дважды и путал счёт шагов в панели.
            return None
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
        """Конец стрима: сначала хвост буфера, потом ``done`` (§3).

        Args:
            reason: ``stop`` | ``length`` | ``cancelled`` | ``error`` — отмена и
                выход за лимит шагов приходят сюда, а не из провайдера.
        """
        await self._tally(self.splitter.flush())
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
    "PAUSE_S",
    "Event",
    "EventBus",
    "EventType",
    "SentenceSplitter",
    "StateName",
    "StreamProjector",
    "StreamState",
    "error_payload",
    "spoken_for",
]
