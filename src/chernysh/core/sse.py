"""Толерантный парсер Server-Sent Events для обоих адаптеров (ТЗ §4.2, §4.3, §18).

Реальные серверы ломают спеку: присылают ``data:`` без ``event:``, вставляют
комментарии-keep-alive, рвут чанки, не присылают ``[DONE]``. Правила:

* пустая строка — граница сообщения (SSE);
* строка, начинающаяся с ``:``, — комментарий, игнорируется;
* несколько ``data:`` в одном событии конкатенируются через ``\\n``;
* ``data: [DONE]`` — терминатор потока (OpenAI; GigaChat v1);
* GigaChat v2 терминатора не имеет — поток заканчиваетсяTransportClosed, а
  признак завершения — ``event: response.message.done``;
* таймаут «тишины» (по умолчанию 30 с) завершает поток без ошибки (§18).

Отклонение от дерева §2 (файл ``core/sse.py`` вместо дублирования в адаптерах)
оформлено в ``docs/adr/0002-shared-sse-parser.md``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

DONE_SENTINEL = "[DONE]"
DEFAULT_IDLE_TIMEOUT_S = 30.0


@dataclass(slots=True)
class SSEMessage:
    """Одно SSE-сообщение.

    Attributes:
        data: тело (уже без префикса ``data:``), склеенное из нескольких строк.
        event: значение поля ``event:`` или пустая строка.
        id: значение поля ``id:``.
    """

    data: str = ""
    event: str = ""
    id: str = ""

    @property
    def is_done(self) -> bool:
        return self.data.strip() == DONE_SENTINEL


@dataclass(slots=True)
class SSEAccumulator:
    """Состояние разбора потока (чтобы :func:`feed` был чистой функцией-редьюсером)."""

    pending_data: list[str] = field(default_factory=list)
    pending_event: str = ""
    pending_id: str = ""

    def feed(self, line: str) -> SSEMessage | None:
        """Скармливать строку; вернуть сообщение на границе (пустая строка)."""
        if not line:
            return self._flush()
        if line.startswith(":"):
            return None
        field_name, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if field_name == "data":
            self.pending_data.append(value)
        elif field_name == "event":
            self.pending_event = value
        elif field_name == "id":
            self.pending_id = value
        return None

    def finish(self) -> SSEMessage | None:
        """Закрыть поток: серверы не обязаны ставить пустую строку в конце."""
        return self._flush()

    def _flush(self) -> SSEMessage | None:
        if not self.pending_data and not self.pending_event:
            return None
        message = SSEMessage(
            data="\n".join(self.pending_data),
            event=self.pending_event,
            id=self.pending_id,
        )
        self.pending_data = []
        self.pending_event = ""
        self.pending_id = ""
        return message


async def iter_sse(
    lines: AsyncIterator[str],
    *,
    idle_timeout_s: float = DEFAULT_IDLE_TIMEOUT_S,
) -> AsyncIterator[SSEMessage]:
    """Разобрать поток строк в сообщения.

    Args:
        lines: ``aiter_lines()`` из ``httpx`` или совместимый асинхронный итератор.
        idle_timeout_s: пауза, после которой поток считается доконченным (§18).

    Yields:
        Сообщения потока, включая ``[DONE]`` — решение о терминаторе принимает
        вызывающий, ему нужен ``finish_reason``.
    """
    state = SSEAccumulator()
    iterator = lines.__aiter__()
    while True:
        try:
            line = await _next_line(iterator, idle_timeout_s)
        except _Idle:
            break
        if line is None:  # поток закрыт сервером
            break
        message = state.feed(line)
        if message is not None:
            yield message
    tail = state.finish()
    if tail is not None:
        yield tail


class _Idle(Exception):
    """Признак таймаута тишины — не ошибка для вызывающего."""


async def _next_line(iterator: AsyncIterator[str], timeout_s: float) -> str | None:
    """Одна строка с таймаутом тишины; ``None`` — конец потока."""
    try:
        return await asyncio.wait_for(iterator.__anext__(), timeout=timeout_s)
    except StopAsyncIteration:
        return None
    except TimeoutError as exc:
        raise _Idle from exc


__all__ = ["DEFAULT_IDLE_TIMEOUT_S", "DONE_SENTINEL", "SSEAccumulator", "SSEMessage", "iter_sse"]
