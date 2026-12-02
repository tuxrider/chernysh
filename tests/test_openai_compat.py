"""OpenAI-совместимый адаптер: стрим, фрагменты tools, деградации (ТЗ §4.3, §14)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from chernysh.core.openai_compat import OpenAICompatProvider
from chernysh.core.provider import ChatRequest, ProviderError
from tests.helpers import (
    GREETING,
    chat_error,
    collect,
    json_response,
    openai_error,
    request_with_schema,
    request_with_tool,
    run,
    sse_response,
    sse_text,
    text_of,
    types,
    user_request,
)

OpenAI = Callable[..., OpenAICompatProvider]
TOOLS = ["tools"]


def request_openai(text: str = "Привет") -> ChatRequest:
    """Запрос под OpenAI-модель (модель берётся из профиля)."""
    return user_request(text, model="qwen2.5:14b")


def test_text_stream_skips_null_content(make_openai: OpenAI) -> None:
    # Arrange: первый чанк содержит ``content: null`` — текст не должен ломаться
    provider = make_openai([sse_response(sse_text("openai_text"))])

    # Act
    events = collect(provider, request_openai())

    # Assert
    assert types(events) == ["delta", "delta", "usage", "finish"]
    assert text_of(events) == GREETING


def test_tool_call_fragments_are_assembled(make_openai: OpenAI) -> None:
    # Arrange: id и имя — из первого фрагмента, arguments — конкатенация (§4.3)
    provider = make_openai([sse_response(sse_text("openai_tools_fragments"))], supports=TOOLS)

    # Act
    events = collect(provider, request_with_tool())

    # Assert
    call = next(event for event in events if event.type == "tool_call")
    assert call.call.id == "call_1"
    assert call.call.name == "read_file"
    assert call.call.arguments == {"path": "README.md"}
    assert types(events)[-1] == "finish"


def test_partial_tool_call_is_not_emitted(make_openai: OpenAI) -> None:
    # Arrange: сервер оборвался на середине аргументов
    partial = (
        'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,'
        '"id":"c1","function":{"name":"read_file","arguments":"{\\"path\\""}}]}}]}\n\n'
    )
    provider = make_openai([sse_response(partial)], supports=TOOLS)

    # Act
    events = collect(provider, request_with_tool())

    # Assert: частичные вызовы наружу не отдаются (§4.3), но и не теряются молча
    assert [event for event in events if event.type == "tool_call"] == []
    assert provider.last_drop_count == 1
    assert events[-1].reason == "stop"


def test_missing_done_marker_finishes_with_estimate(make_openai: OpenAI) -> None:
    # Arrange: сервер не прислал ни [DONE], ни usage
    provider = make_openai([sse_response(sse_text("openai_no_done"))])

    # Act
    events = collect(provider, request_openai())

    # Assert: оценка len//4 с пометкой — в озвучку она не пойдёт (§4.3)
    assert types(events) == ["delta", "delta", "usage", "finish"]
    assert events[-2].estimated is True


@pytest.mark.parametrize(
    "key",
    ["reasoning_content", "reasoning"],
    ids=["vllm-deepseek", "ollama"],
)
def test_reasoning_keys_become_reasoning_events(make_openai: OpenAI, key: str) -> None:
    # Arrange: у разных рантаймов разные имена поля (ТЗ §19.8)
    body = (
        f'data: {{"choices":[{{"index":0,"delta":{{"{key}":"Думаю"}}}}]}}\n\n'
        'data: {"choices":[{"index":0,"delta":{"content":"Привет."},'
        '"finish_reason":"stop"}]}\n\n'
        "data: [DONE]\n\n"
    )
    provider = make_openai([sse_response(body)])

    # Act
    events = collect(provider, request_openai())

    # Assert: рассуждения идут отдельным типом, не в текст ответа
    assert types(events) == ["reasoning", "delta", "usage", "finish"]
    assert text_of(events) == "Привет."


def test_whole_json_instead_of_sse_is_not_an_error(make_openai: OpenAI) -> None:
    # Arrange: сервер проигнорировал ``stream: true`` (§4.3)
    completion = {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": GREETING},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8},
    }
    provider = make_openai([json_response(completion)])

    # Act
    events = collect(provider, request_openai())

    # Assert
    assert text_of(events) == GREETING
    assert types(events)[-1] == "finish"


def test_tools_rejection_degrades_to_dialog_mode(make_openai: OpenAI) -> None:
    # Arrange: модель не умеет tools — сервер отвечает 400
    provider = make_openai(
        [
            openai_error(400, "this model does not support tools", code="invalid_request"),
            sse_response(sse_text("openai_text")),
        ],
        supports=TOOLS,
    )

    # Act
    events = collect(provider, request_with_tool())

    # Assert: повтор без инструментов, ответ получен, возможности обновлены (§4.4)
    assert text_of(events) == GREETING
    assert run(provider.capabilities()).tools is False


def test_max_completion_tokens_switch_after_400(make_openai: OpenAI) -> None:
    # Arrange: сервер знает только ``max_completion_tokens`` (§4.3)
    provider = make_openai(
        [
            chat_error(
                400,
                "Unsupported parameter: 'max_tokens' is not supported; "
                "use 'max_completion_tokens' instead",
            ),
            sse_response(sse_text("openai_text")),
        ]
    )

    # Act
    events = collect(provider, request_openai())

    # Assert
    assert text_of(events) == GREETING
    assert provider.profile.use_max_completion_tokens is True
    assert "max_completion_tokens" in provider.server.last_body


def test_bearer_header_only_with_secret(make_openai: OpenAI) -> None:
    # Arrange: локальный сервер работает без ключа
    provider = make_openai([sse_response(sse_text("openai_text"))], secret="")

    # Act
    collect(provider, request_openai())

    # Assert
    assert "authorization" not in provider.server.requests[-1].headers


def test_bearer_header_is_sent_when_secret_set(make_openai: OpenAI) -> None:
    # Arrange
    provider = make_openai([sse_response(sse_text("openai_text"))], secret="sk-test")

    # Act
    collect(provider, request_openai())

    # Assert
    assert provider.server.requests[-1].headers["Authorization"] == "Bearer sk-test"


def test_profile_headers_are_merged(make_openai: OpenAI) -> None:
    # Arrange: OpenRouter требует HTTP-Referer и X-Title (ТЗ §4.3)
    provider = make_openai([sse_response(sse_text("openai_text"))], headers={"X-Title": "Chernysh"})

    # Act
    collect(provider, request_openai())

    # Assert
    assert provider.server.requests[-1].headers["X-Title"] == "Chernysh"


def test_stream_options_request_usage(make_openai: OpenAI) -> None:
    # Arrange
    provider = make_openai([sse_response(sse_text("openai_text"))])

    # Act
    collect(provider, request_openai())

    # Assert
    assert provider.server.last_body["stream_options"] == {"include_usage": True}


def test_response_format_prefers_json_schema(make_openai: OpenAI) -> None:
    # Arrange
    provider = make_openai([sse_response(sse_text("openai_text"))], supports=["json_schema"])

    # Act
    collect(provider, request_with_schema())

    # Assert: вложенная форма OpenAI, не gigachat-плоская (§4.3)
    assert provider.server.last_body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "answer", "schema": {"type": "object"}, "strict": True},
    }


def test_response_format_falls_back_to_json_object(make_openai: OpenAI) -> None:
    # Arrange: сервер без строгой схемы (llama.cpp, Ollama)
    provider = make_openai([sse_response(sse_text("openai_text"))], supports=[])

    # Act
    collect(provider, request_with_schema())

    # Assert
    assert provider.server.last_body["response_format"] == {"type": "json_object"}


def test_tools_are_omitted_without_capability(make_openai: OpenAI) -> None:
    # Arrange: ``supports`` пуст — автопробы ещё не было (§4.4)
    provider = make_openai([sse_response(sse_text("openai_text"))], supports=[])

    # Act
    collect(provider, request_with_tool())

    # Assert: инструменты не улетают на сервер, который их не понимает
    assert "tools" not in provider.server.last_body


def test_content_filter_finish_reason_is_preserved(make_openai: OpenAI) -> None:
    # Arrange
    body = (
        'data: {"choices":[{"index":0,"delta":{"content":"..."},'
        '"finish_reason":"content_filter"}]}\n\ndata: [DONE]\n\n'
    )
    provider = make_openai([sse_response(body)])

    # Act
    events = collect(provider, request_openai())

    # Assert
    assert events[-1].reason == "content_filter"


def test_quota_error_maps_to_auth_code(make_openai: OpenAI) -> None:
    # Arrange
    provider = make_openai([openai_error(429, "quota exceeded", code="insufficient_quota")])

    # Act / Assert (§4.5: «Закончилась квота провайдера.»)
    with pytest.raises(ProviderError) as info:
        collect(provider, request_openai())
    assert info.value.i18n_key == "error.quota.spoken"


def test_5xx_retries_only_once(make_openai: OpenAI) -> None:
    # Arrange: у OpenAI-адаптера на 5xx одна попытка повтора (ТЗ §4.3)
    provider = make_openai(
        [chat_error(500), chat_error(500), sse_response(sse_text("openai_text"))]
    )

    # Act / Assert
    with pytest.raises(ProviderError) as info:
        collect(provider, request_openai())
    assert info.value.code == "server"
    assert len(provider.server.chat_paths()) == 2


def test_count_tokens_is_none_without_endpoint(make_openai: OpenAI) -> None:
    # Arrange: счётчика токенов у OpenAI-совместимых серверов нет (§4.4)
    provider = make_openai([])

    # Act / Assert
    assert run(provider.count_tokens([])) is None


def test_models_lists_ids(make_openai: OpenAI) -> None:
    # Arrange
    provider = make_openai([json_response({"data": [{"id": "qwen2.5:14b"}, {"id": "llama3"}]})])

    # Act
    models = run(provider.models())

    # Assert
    assert models == ["qwen2.5:14b", "llama3"]


def test_models_failure_is_empty_list(make_openai: OpenAI) -> None:
    # Arrange: эндпоинт /models недоступен — профиль живёт с явной моделью (§4.3)
    provider = make_openai([chat_error(404)])

    # Act
    models = run(provider.models())

    # Assert
    assert models == []
