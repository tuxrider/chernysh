"""Парсер SSE: границы сообщений, комментарии, обрывы (ТЗ §4.3, §18)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from chernysh.core.sse import SSEAccumulator, SSEMessage, iter_sse


async def _lines(items: list[str]) -> AsyncIterator[str]:
    for item in items:
        yield item


def _collect(lines: list[str], **kwargs: float) -> list[SSEMessage]:
    async def _go() -> list[SSEMessage]:
        return [message async for message in iter_sse(_lines(lines), **kwargs)]

    return asyncio.run(_go())


def test_blank_line_ends_message() -> None:
    # Act
    messages = _collect(['data: {"a": 1}', ""])

    # Assert
    assert [message.data for message in messages] == ['{"a": 1}']


def test_comment_lines_are_ignored() -> None:
    # Act
    messages = _collect([": keep-alive", 'data: "x"', ""])

    # Assert
    assert [message.data for message in messages] == ['"x"']


def test_multiple_data_lines_join_with_newline() -> None:
    # Act
    messages = _collect(["data: first", "data: second", ""])

    # Assert
    assert messages[0].data == "first\nsecond"


def test_event_field_is_kept_apart_from_data() -> None:
    # Act
    messages = _collect(["event: response.message.done", 'data: {"finish_reason": "stop"}', ""])

    # Assert
    assert messages[0].event == "response.message.done"
    assert messages[0].data == '{"finish_reason": "stop"}'


def test_done_sentinel_is_recognised() -> None:
    # Act
    messages = _collect(["data: [DONE]", ""])

    # Assert
    assert messages[0].is_done is True


def test_message_is_flushed_without_trailing_blank_line() -> None:
    # Arrange: сервер закрыл соединение сразу после data:
    # Act
    messages = _collect(['data: {"last": true}'])

    # Assert
    assert [message.data for message in messages] == ['{"last": true}']


def test_idle_timeout_finishes_stream_instead_of_failing() -> None:
    # Arrange
    async def _slow() -> AsyncIterator[str]:
        yield 'data: {"a": 1}'
        yield ""
        await asyncio.sleep(0.3)
        yield 'data: {"never": "arrives"}'

    async def _go() -> list[SSEMessage]:
        return [message async for message in iter_sse(_slow(), idle_timeout_s=0.05)]

    # Act
    messages = asyncio.run(_go())

    # Assert: тишина 30 с (у нас 50 мс) — это завершение по finish_reason, не ошибка
    assert [message.data for message in messages] == ['{"a": 1}']


@pytest.mark.parametrize(
    ("line", "expected_event"),
    [
        ("event: response.message.delta", "response.message.delta"),
        ("event:x", "x"),
    ],
    ids=["space", "no-space"],
)
def test_event_field_parsing(line: str, expected_event: str) -> None:
    # Arrange
    state = SSEAccumulator()

    # Act
    state.feed(line)
    message = state.finish()

    # Assert
    assert message is not None
    assert message.event == expected_event


def test_event_field_without_data_still_delimits_a_message() -> None:
    # Arrange
    state = SSEAccumulator()

    # Act
    state.feed("event: response.message.delta")

    # Assert: граница — пустая строка, не поле event
    assert state.feed("") is not None
    assert state.finish() is None
