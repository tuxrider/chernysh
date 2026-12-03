"""Проба возможностей и деградация (ТЗ §4.4)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

from chernysh.core.capabilities import (
    PROBE_TOOL_NAME,
    PROBE_TTL_S,
    CachedCapabilities,
    MemoryCache,
    ProbeResult,
    SettingCache,
    cache_key,
    probe,
)
from chernysh.core.provider import (
    Capabilities,
    ChatRequest,
    Delta,
    Finish,
    ProviderError,
    ProviderEvent,
    ToolCall,
    ToolCallEvent,
)
from chernysh.core.session import Sessions

T0 = 1_700_000_000.0


class StubProvider:
    """Фейковый провайдер: отдаёт заранее заготовленные события по типу пробы."""

    kind = "openai"
    name = "stub"

    def __init__(
        self,
        *,
        tools_events: list[ProviderEvent] | None = None,
        json_events: list[ProviderEvent] | None = None,
        tools_error: ProviderError | None = None,
        json_error: ProviderError | None = None,
    ) -> None:
        self.tools_events = tools_events or [Delta(text="ok")]
        self.json_events = json_events or [Delta(text="{}"), Finish(reason="stop")]
        self.tools_error = tools_error
        self.json_error = json_error
        self.requests: list[ChatRequest] = []
        self.calls = 0

    async def capabilities(self) -> Capabilities:
        return Capabilities(stream=True, source="default")

    async def chat(self, req: ChatRequest) -> AsyncIterator[ProviderEvent]:
        self.requests.append(req)
        tools_probe = bool(req.tools)
        events = self.tools_events if tools_probe else self.json_events
        error = self.tools_error if tools_probe else self.json_error
        if error is not None:
            raise error
        for event in events:
            yield event

    async def aclose(self) -> None:
        self.calls += 1


def tools_rejection() -> ProviderError:
    return ProviderError(
        "validation",
        i18n_key="error.too_big.spoken",
        detail="400 Bad Request: this model does not support tools",
    )


def json_rejection() -> ProviderError:
    return ProviderError(
        "validation",
        i18n_key="error.too_big.spoken",
        detail="response_format json_schema is not supported",
    )


def test_tools_probe_success_sets_capability() -> None:
    # Arrange
    provider = StubProvider(tools_events=[ToolCallEvent(call=ToolCall(name=PROBE_TOOL_NAME))])

    # Act
    result: ProbeResult = run_probe(provider)

    # Assert
    assert result.capabilities.tools is True
    assert result.ok is True


def test_tools_rejection_degrades_without_failing() -> None:
    # Arrange
    provider = StubProvider(tools_error=tools_rejection())

    # Act
    result = run_probe(provider)

    # Assert: озвучивается один раз за сессию, агент уходит в режим диалога (§4.4)
    assert result.capabilities.tools is False
    assert "cap.probe.tools.denied" in result.notes
    assert result.ok is True


def test_tools_ignored_by_model_is_recorded() -> None:
    # Arrange: сервер проигнорировал tools и ответил текстом
    provider = StubProvider(tools_events=[Delta(text="ok"), Finish(reason="stop")])

    # Act
    result = run_probe(provider)

    # Assert
    assert result.capabilities.tools is False
    assert "cap.probe.tools.ignored" in result.notes


def test_json_schema_rejection_is_recorded() -> None:
    # Arrange
    provider = StubProvider(json_error=json_rejection())

    # Act
    result = run_probe(provider)

    # Assert: фолбэк на json_object — решение принимает адаптер (§4.3)
    assert result.capabilities.json_schema is False
    assert "cap.probe.json.denied" in result.notes


def test_probe_uses_one_token_and_zero_temperature() -> None:
    # Arrange
    provider = StubProvider()

    # Act
    run_probe(provider)

    # Assert: проба не должна стоить токенов и влиять на выборку (§4.4)
    assert {request.max_tokens for request in provider.requests} == {1}
    assert {request.temperature for request in provider.requests} == {0.0}
    assert all(request.probe for request in provider.requests)


def test_probe_names_its_own_tool() -> None:
    # Arrange
    provider = StubProvider()

    # Act
    run_probe(provider)

    # Assert: фиктивный инструмент отличим от реальных (§4.4)
    tools = provider.requests[0].tools
    assert [tool.name for tool in tools] == [PROBE_TOOL_NAME]


def test_result_is_cached_for_a_day() -> None:
    # Arrange
    provider = StubProvider()
    cache = MemoryCache()

    # Act
    run_probe(provider, cache=cache)
    provider.requests.clear()
    second = run_probe(provider, cache=cache)

    # Assert: второй вызов не ходит в сеть
    assert second.from_cache is True
    assert provider.requests == []


def test_forced_probe_ignores_cache() -> None:
    # Arrange
    provider = StubProvider()
    cache = MemoryCache()
    run_probe(provider, cache=cache)
    provider.requests.clear()

    # Act
    second = run_probe(provider, cache=cache, force=True)

    # Assert (``chernysh doctor --probe``): два запроса заново
    assert second.from_cache is False
    assert len(provider.requests) == 2


def test_cache_expires_after_ttl() -> None:
    # Arrange
    cache = MemoryCache()
    cache.set(cache_key("stub", "m"), CachedCapabilities(Capabilities(tools=True), stored_at=T0))

    # Act / Assert (§4.4: TTL 24 ч)
    assert cache.get(cache_key("stub", "m")).fresh(T0 + 24 * 3600 - 1) is True
    assert cache.get(cache_key("stub", "m")).fresh(T0 + 24 * 3600 + 1) is False


def test_network_failure_marks_probe_not_ok() -> None:
    # Arrange: обе пробы падают по сети
    failure = ProviderError("network", i18n_key="error.network.spoken", detail="connect error")
    provider = StubProvider(tools_error=failure, json_error=failure)

    # Act
    result = run_probe(provider)

    # Assert: проба не должна ронять приложение, но и не притворяется успехом
    assert result.ok is False
    assert result.error is failure
    assert result.capabilities.source == "default"


def test_probe_key_includes_profile_and_model() -> None:
    # Act / Assert: результат привязан к паре «профиль + модель» (§4.4)
    assert cache_key("local", "qwen2.5:14b") == "capabilities:local:qwen2.5:14b"


def test_probe_cache_survives_a_restart(tmp_path: Path) -> None:
    """§4.4: сутки кэша имеют смысл, только если он переживает перезапуск."""
    # Arrange
    path = tmp_path / "data.db"
    provider = StubProvider()
    with Sessions(path) as store:
        run_probe(provider, cache=SettingCache(store))
    provider.requests.clear()

    # Act: «перезапуск» — тот же файл, другое хранилище и другой провайдер
    with Sessions(path) as reopened:
        again = run_probe(StubProvider(), cache=SettingCache(reopened))

    # Assert: в сеть не ходили (§5: `doctor` без `--probe` тоже платит один раз)
    assert again.from_cache is True
    assert provider.requests == []


def test_stale_probe_is_repeated_after_restart(tmp_path: Path) -> None:
    """Запись старше 24 ч — не кэш (§4.4)."""
    # Arrange
    path = tmp_path / "data.db"
    with Sessions(path) as store:
        SettingCache(store).set(
            cache_key("stub", "m"),
            CachedCapabilities(Capabilities(tools=True), stored_at=T0 - PROBE_TTL_S),
        )

    # Act
    provider = StubProvider()
    with Sessions(path) as reopened:
        result = run_probe(provider, cache=SettingCache(reopened), clock=lambda: T0)

    # Assert
    assert result.from_cache is False
    assert provider.requests


def test_cache_roundtrip_keeps_capabilities(tmp_path: Path) -> None:
    """Из таблицы возвращается то же, что записали, включая флаги."""
    # Act
    with Sessions(tmp_path / "data.db") as store:
        cache = SettingCache(store)
        cache.set(
            cache_key("stub", "m"),
            CachedCapabilities(
                Capabilities(stream=True, tools=True, json_schema=False), stored_at=T0
            ),
        )
        got = cache.get(cache_key("stub", "m"))

    # Assert
    assert got is not None
    assert got.stored_at == T0
    assert got.capabilities.stream is True
    assert got.capabilities.tools is True
    assert got.capabilities.json_schema is False


def test_broken_cache_record_counts_as_a_miss(tmp_path: Path) -> None:
    """Порченая или чужая запись — промах кэша, а не исключение (§17.6)."""
    # Arrange
    key = cache_key("stub", "m")
    with Sessions(tmp_path / "data.db") as store:
        store.set_setting(key, "не json")

        # Act / Assert
        assert SettingCache(store).get(key) is None
        store.set_setting(key, json.dumps({"stored_at": T0}))
        assert SettingCache(store).get(key) is None


def run_probe(provider: StubProvider, **kwargs: object) -> ProbeResult:
    import asyncio

    return asyncio.run(probe(provider, model="m", **kwargs))


__all__ = ["StubProvider", "run_probe"]
