"""GigaChat: разбор SSE v1/v2, сериализация запроса, фолбэк протокола (ТЗ §4.1–§4.2).

``protocol="v1"`` в тестах v1-фикстур указан явно: для ``GigaChat-2*`` автовыбор
отдаёт приоритет v2 (ТЗ §4.2), и без явного протокола тест проверял бы не то.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from chernysh.core.gigachat import GigaChatProvider, _has_tool_history
from chernysh.core.provider import Capabilities, Message, ProviderError
from tests.helpers import (
    GREETING,
    chat_error,
    collect,
    json_response,
    request_with_schema,
    request_with_tool,
    request_with_tool_result,
    sse_response,
    sse_text,
    text_of,
    types,
    user_request,
)

Giga = Callable[..., GigaChatProvider]

NO_STREAM = Capabilities(stream=False, tools=True, json_schema=True, token_count=True)


def test_v1_stream_yields_text_then_usage_then_done(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v1_text"))], protocol="v1")

    # Act
    events = collect(provider)

    # Assert
    assert types(events) == ["delta", "delta", "usage", "finish"]
    assert text_of(events) == GREETING


def test_v2_stream_matches_v1(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v2_text"))], protocol="v2")

    # Act
    events = collect(provider)

    # Assert: порядок событий одинаков в обоих протоколах (контракт, ТЗ §14)
    assert types(events) == ["delta", "delta", "usage", "finish"]
    assert events[-1].reason == "stop"


def test_v2_content_array_of_text_parts(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v2_content_array"))], protocol="v2")

    # Act
    events = collect(provider)

    # Assert: ``content`` массивом — тоже текст, без потерь (ТЗ §19.6)
    assert text_of(events) == GREETING


def test_v2_tool_call_carries_parsed_arguments(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v2_tools"))], protocol="v2")

    # Act
    events = collect(provider, request_with_tool())

    # Assert
    call = next(event for event in events if event.type == "tool_call")
    assert call.call.name == "get_weather"
    assert call.call.arguments == {"city": "Болхов"}
    assert events[-1].reason == "tool_calls"


def test_v2_blacklist_maps_to_content_filter(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v2_blocked"))], protocol="v2")

    # Act
    events = collect(provider)

    # Assert: цензура — отдельная причина завершения, не пустой ответ (§4.3)
    assert events[-1].reason == "content_filter"


def test_done_marker_does_not_duplicate_finish(make_gigachat: Giga) -> None:
    # Arrange: v1 присылает finish_reason, а следом — data: [DONE]
    provider = make_gigachat([sse_response(sse_text("gigachat_v1_text"))], protocol="v1")

    # Act
    events = collect(provider)

    # Assert
    assert types(events).count("finish") == 1


def test_unparsable_chunk_is_counted_not_hidden(make_gigachat: Giga) -> None:
    # Arrange
    broken = 'data: {"unexpected": true}\n\ndata: not-json\n\ndata: [DONE]\n\n'
    provider = make_gigachat([sse_response(broken)], protocol="v1")

    # Act
    events = collect(provider)

    # Assert: молчаливый пропуск запрещён — счётчик доступен вызывающему (§17.11)
    assert provider.last_drop_count == 1
    assert types(events) == ["usage", "finish"]
    assert events[0].estimated is True


def test_v2_update_interval_is_seconds(make_gigachat: Giga) -> None:
    # Arrange: 600 мс из конфига (ТЗ §4.2)
    provider = make_gigachat(
        [sse_response(sse_text("gigachat_v2_text"))], protocol="v2", update_interval_ms=600
    )

    # Act
    collect(provider)

    # Assert: api.yml измеряет поле секундами — ADR-0003
    assert provider.server.last_body["model_options"]["update_interval"] == 0.6


def test_v1_update_interval_is_top_level(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v1_text"))], protocol="v1")

    # Act
    collect(provider)

    # Assert
    body = provider.server.last_body
    assert body["update_interval"] == 0.6
    assert "model_options" not in body


def test_v2_tools_serialise_into_functions_specifications(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v2_text"))], protocol="v2")

    # Act
    collect(provider, request_with_tool())

    # Assert
    specifications = provider.server.last_body["tools"][0]["functions"]["specifications"]
    assert specifications[0]["name"] == "get_weather"


def test_v1_functions_are_flat(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v1_text"))], protocol="v1")

    # Act
    collect(provider, request_with_tool())

    # Assert
    body = provider.server.last_body
    assert body["functions"][0]["name"] == "get_weather"
    assert "tools" not in body


def test_v2_message_content_is_array_with_text(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v2_text"))], protocol="v2")

    # Act
    collect(provider)

    # Assert
    assert provider.server.last_body["messages"][0] == {
        "role": "user",
        "content": [{"text": "Привет"}],
    }


def test_tool_result_maps_to_function_result_part(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v2_text"))], protocol="v2")

    # Act
    collect(provider, request_with_tool_result())

    # Assert: в v2 результат — ``content[].function_result`` (api.yml, Message)
    message = provider.server.last_body["messages"][-1]
    assert message["role"] == "tool"
    assert message["content"][0]["function_result"]["name"] == "get_weather"


def test_tool_result_maps_to_function_role_in_v1(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v1_text"))], protocol="v1")

    # Act
    collect(provider, request_with_tool_result())

    # Assert: в v1 — роль ``function`` с именем (api.yml, ``message`` oneOf)
    message = provider.server.last_body["messages"][-1]
    assert message["role"] == "function"
    assert message["name"] == "get_weather"


def test_response_format_uses_gigachat_shape(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v2_text"))], protocol="v2")

    # Act
    collect(provider, request_with_schema())

    # Assert: не вложенный ``json_schema.json_schema``, как у OpenAI (§4.3)
    assert provider.server.last_body["model_options"]["response_format"] == {
        "type": "json_schema",
        "schema": {"type": "object"},
        "strict": True,
    }


def test_auto_protocol_falls_back_to_v1_on_422(make_gigachat: Giga) -> None:
    # Arrange: v2 отдал 422 на неподдерживаемое поле
    provider = make_gigachat([chat_error(422), sse_response(sse_text("gigachat_v1_text"))])

    # Act
    events = collect(provider)

    # Assert: пользователь получил ответ, а не ошибку (ТЗ §4.2)
    assert text_of(events) == GREETING
    assert provider.server.chat_paths() == ["/v2/chat/completions", "/v1/chat/completions"]


def test_explicit_protocol_does_not_fall_back(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([chat_error(422)], protocol="v2")

    # Act / Assert: явный протокол — ошибка наружу, без тихой подмены
    with pytest.raises(ProviderError) as info:
        collect(provider)
    assert info.value.code == "validation"
    assert provider.server.chat_paths() == ["/v2/chat/completions"]


def test_non_stream_mode_parses_whole_json(make_gigachat: Giga) -> None:
    # Arrange: ответ в форме ChatCompletionV2Response (ТЗ §4.4 «нет stream»)
    completion = {
        "model": "GigaChat-2",
        "messages": [{"role": "assistant", "content": [{"text": GREETING}]}],
        "finish_reason": "stop",
        "usage": {"input_tokens": 4, "output_tokens": 6, "total_tokens": 10},
    }
    provider = make_gigachat([json_response(completion)], protocol="v2")
    provider.set_capabilities(NO_STREAM)

    # Act
    events = collect(provider)

    # Assert
    assert text_of(events) == GREETING
    assert types(events)[-1] == "finish"
    assert provider.server.last_body["stream"] is False


def test_missing_secret_fails_before_network(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v1_text"))], secret="")

    # Act / Assert
    with pytest.raises(ProviderError) as info:
        collect(provider)
    assert info.value.code == "auth"
    assert provider.server.token_calls == 0


def test_request_has_trace_headers(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v1_text"))], protocol="v1")

    # Act
    collect(provider, user_request())

    # Assert: X-Request-ID и User-Agent на каждом запросе (ТЗ §4.2)
    request = provider.server.requests[-1]
    assert request.headers["X-Request-ID"]
    assert request.headers["User-Agent"].startswith("chernysh/")
    assert request.headers["Authorization"] == "Bearer tok-1"


# --- живая форма v2: `messages[]` без `choices` (замер 2026-12-04) ----------------

LIVE_V2_DELTA = (
    "event: response.message.delta\n"
    'data: {"model":"GigaChat-2:2.0.30.01","created_at":1796413518,'
    '"messages":[{"role":"assistant","content":[{"text":"Август"}]}]}\n\n'
)
LIVE_V2_DONE = (
    "event: response.message.done\n"
    'data: {"model":"GigaChat-2:2.0.30.01","created_at":1796413518,"finish_reason":"stop",'
    '"usage":{"input_tokens":20,"output_tokens":4,"total_tokens":24}}\n\n'
)


def test_v2_messages_without_choices_still_yields_text(make_gigachat: Giga) -> None:
    """Пример в спеке показывает `choices[].delta`, живой сервер отдаёт `messages[]`.

    Разбирались только `choices` — и ответ терялся молча: «Модель не вернула текста»
    при HTTP 200 (§17.11: расхождение фиксировать, а не подгонять молча).
    """
    # Arrange
    provider = make_gigachat([sse_response(LIVE_V2_DELTA + LIVE_V2_DONE)], protocol="v2")

    # Act
    events = collect(provider)

    # Assert
    assert types(events) == ["delta", "usage", "finish"]
    assert text_of(events) == "Август"


def test_v2_string_content_is_read_too(make_gigachat: Giga) -> None:
    # Arrange: та же форма, но `content` строкой (§19, вопрос 6)
    body = LIVE_V2_DELTA.replace('"content":[{"text":"Август"}]', '"content":"Тепло"')
    provider = make_gigachat([sse_response(body + LIVE_V2_DONE)], protocol="v2")

    # Act / Assert
    assert text_of(collect(provider)) == "Тепло"


def test_v2_done_replay_is_not_spoken_twice(make_gigachat: Giga) -> None:
    """Если `done` повторит весь текст, двойная озвучка хуже тишины (§8)."""
    # Arrange
    done = LIVE_V2_DONE.replace(
        '"finish_reason":"stop"',
        '"messages":[{"role":"assistant","content":[{"text":"Август"}]}],"finish_reason":"stop"',
    )
    provider = make_gigachat([sse_response(LIVE_V2_DELTA + done)], protocol="v2")

    # Act
    events = collect(provider)

    # Assert
    assert text_of(events) == "Август"
    assert types(events).count("delta") == 1


# --- круг инструментов на проводе (замер 2026-12-04, ADR-0021) --------------------


def test_v2_function_result_is_json(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v2_text"))], protocol="v2")

    # Act
    collect(provider, request_with_tool_result())

    # Assert: текстом сервер результат не принимает — 422 «JSON parse error»
    part = provider.server.last_body["messages"][-1]["content"][0]["function_result"]
    assert part["name"] == "get_weather"
    assert json.loads(part["result"]) == {"text": '{"temp": 12}'}


def test_v1_function_content_is_json(make_gigachat: Giga) -> None:
    # Arrange
    provider = make_gigachat([sse_response(sse_text("gigachat_v1_text"))], protocol="v1")

    # Act
    collect(provider, request_with_tool_result())

    # Assert: v1 требует роль `function` и тот же JSON (400 на текст)
    message = provider.server.last_body["messages"][-1]
    assert message["role"] == "function" and message["name"] == "get_weather"
    assert json.loads(message["content"]) == {"text": '{"temp": 12}'}


def test_plain_text_result_survives_the_wrap(make_gigachat: Giga) -> None:
    # Arrange: обычный результат инструмента — человекочитаемая строка, не JSON
    request = user_request().model_copy(
        update={
            "messages": [
                Message(
                    role="tool",
                    content="Файл вне песочницы: ../secret.txt",
                    function_name="read_file",
                )
            ]
        }
    )
    provider = make_gigachat([sse_response(sse_text("gigachat_v2_text"))], protocol="v2")

    # Act
    collect(provider, request)

    # Assert: текст не потерялся и не сломал запрос
    result = provider.server.last_body["messages"][-1]["content"][0]["function_result"]["result"]
    assert json.loads(result)["text"] == "Файл вне песочницы: ../secret.txt"


def test_tool_history_blocks_the_protocol_fallback() -> None:
    """422 «нет такого поля в v2» — фолбэк; 422 внутри круга — ошибка (§4.2)."""
    # Arrange
    plain = {
        "messages": [{"role": "user", "content": [{"text": "привет"}]}],
        "tools": [{"functions": {}}],
    }
    round_two = {
        "messages": [
            {"role": "user", "content": [{"text": "погоди?"}]},
            {"role": "assistant", "content": [{"function_call": {"name": "get_weather"}}]},
            {
                "role": "tool",
                "content": [{"function_result": {"name": "get_weather", "result": "{}"}}],
            },
        ]
    }

    # Act / Assert
    assert _has_tool_history(round_two) is True
    assert _has_tool_history(plain) is False
