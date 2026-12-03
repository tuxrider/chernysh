"""Проба возможностей провайдера (ТЗ §4.4).

Один вызов на пару «профиль + модель»: ``max_tokens=1``, ``temperature=0``,
фиктивный инструмент ``chernysh_probe``, таймаут 8 с, результат в кэш на 24 ч.
``chernysh doctor --probe`` запускает принудительно и озвучивает итог одной
фразой.

Проба намеренно не поднимает исключений: отказ сети или каприз локального
сервера — это данные, их возвращают в :class:`ProbeResult`, а решение «говорить
или нет» принимает вызывающий (:mod:`chernysh.__main__`).
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from .provider import (
    Capabilities,
    ChatRequest,
    Delta,
    Message,
    ProviderError,
    ProviderEvent,
    ToolCallEvent,
    ToolSpec,
    Usage,
)

PROBE_TOOL_NAME = "chernysh_probe"
PROBE_PROMPT = "OK"
PROBE_TIMEOUT_S = 8.0
PROBE_TTL_S = 24 * 3600.0
#: признаки отказа в формулировках серверов (Ollama, llama.cpp, vLLM, OpenRouter)
TOOL_DENIED_HINTS = ("tool", "function", "support")
JSON_DENIED_HINTS = ("response_format", "json_schema", "json")


class ProbeClock(Protocol):
    """Протокол источника времени — подменяется в тестах TTL."""

    def __call__(self) -> float: ...


@dataclass(frozen=True, slots=True)
class CachedCapabilities:
    """Значение кэша: возможности + момент записи."""

    capabilities: Capabilities
    stored_at: float

    def fresh(self, now: float, ttl_s: float = PROBE_TTL_S) -> bool:
        return now - self.stored_at < ttl_s


class CapabilitiesCache(Protocol):
    """Хранилище результатов пробы: :class:`MemoryCache` или :class:`SettingCache`."""

    def get(self, key: str) -> CachedCapabilities | None: ...

    def set(self, key: str, value: CachedCapabilities) -> None: ...


class MemoryCache:
    """Кэш одного процесса — для тестов и одноразовых вызовов.

    Реальный CLI использует :class:`SettingCache`: сутки из §4.4 имеют смысл
    только если кэш переживает перезапуск.
    """

    def __init__(self) -> None:
        self._data: dict[str, CachedCapabilities] = {}

    def get(self, key: str) -> CachedCapabilities | None:
        return self._data.get(key)

    def set(self, key: str, value: CachedCapabilities) -> None:
        self._data[key] = value


class SettingStore(Protocol):
    """Минимум хранилища «ключ → строка»; его даёт ``core.session.Sessions`` (§6.3)."""

    def setting(self, key: str, default: str = "") -> str: ...

    def set_setting(self, key: str, value: str) -> None: ...


class SettingCache:
    """Кэш пробы в таблице ``settings`` (§4.4: 24 ч переживают перезапуск).

    Хранит JSON. Битая или чужая запись — промах кэша, а не ошибка: проба
    просто выполняется заново (§17.6 — пользователь не видит трейсбека).
    """

    def __init__(self, store: SettingStore) -> None:
        self._store = store

    def get(self, key: str) -> CachedCapabilities | None:
        raw = self._store.setting(key)
        if not raw:
            return None
        try:
            payload = json.loads(raw)
            capabilities = Capabilities(**payload["capabilities"])
            stored_at = float(payload["stored_at"])
        except (KeyError, TypeError, ValueError):
            return None
        return CachedCapabilities(capabilities, stored_at)

    def set(self, key: str, value: CachedCapabilities) -> None:
        payload = {
            # pydantic-модель, не dataclass: сериализует сам model_dump
            "capabilities": value.capabilities.model_dump(),
            "stored_at": value.stored_at,
        }
        self._store.set_setting(key, json.dumps(payload, ensure_ascii=False))


@dataclass(slots=True)
class ProbeResult:
    """Итог пробы.

    Attributes:
        capabilities: обновлённые возможности (частично — отказ не стирает known).
        ok: проба дошла до конца хотя бы по одному сценарию.
        from_cache: значение взято из кэша, запросов не было.
        notes: ключи i18n и технические пометки для ``doctor``.
        error: последняя ошибка, если полезной информации нет.
    """

    capabilities: Capabilities
    ok: bool
    from_cache: bool = False
    notes: list[str] = field(default_factory=list)
    error: ProviderError | None = None


def cache_key(profile: str, model: str) -> str:
    """Ключ кэша ``capabilities:<profile>:<model>`` (ТЗ §4.4)."""
    return f"capabilities:{profile}:{model}"


def _probe_request(model: str, *, with_tools: bool, with_schema: bool) -> ChatRequest:
    tools = (
        [
            ToolSpec(
                name=PROBE_TOOL_NAME,
                description="Служебная проверка: модель поддерживает вызов инструментов.",
                parameters={
                    "type": "object",
                    "properties": {"value": {"type": "string"}},
                    "required": ["value"],
                },
            )
        ]
        if with_tools
        else []
    )
    schema = (
        {"type": "object", "properties": {"ok": {"type": "string"}}, "required": ["ok"]}
        if with_schema
        else None
    )
    return ChatRequest(
        model=model,
        messages=[Message(role="user", content=PROBE_PROMPT)],
        tools=tools,
        temperature=0.0,
        max_tokens=1,
        stream=True,
        response_schema=schema,
        probe=True,
    )


async def _collect(
    provider: Any, req: ChatRequest, timeout_s: float
) -> tuple[list[ProviderEvent], ProviderError | None]:
    """Собрать события пробы с таймаутом. Исключения превращаются в данные."""
    events: list[ProviderEvent] = []
    try:
        async with asyncio.timeout(timeout_s):
            async for event in provider.chat(req):
                events.append(event)
                if isinstance(event, (Usage, ToolCallEvent)):
                    # дальше идёт дописывание аргументов — для пробы это лишнее
                    break
    except ProviderError as exc:
        return events, exc
    except TimeoutError:
        return events, ProviderError(
            "network",
            i18n_key="error.timeout.spoken",
            detail=f"probe timeout {timeout_s}s",
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - проба не должна ронять приложение
        return events, ProviderError(
            "internal", i18n_key="error.internal.spoken", detail=f"{type(exc).__name__}: {exc}"
        )
    return events, None


def _apply_tools(
    caps: Capabilities, events: list[ProviderEvent], error: ProviderError | None
) -> list[str]:
    """Вердикт по tools + заметки для ``doctor`` (ТЗ §4.4)."""
    notes: list[str] = []
    if any(isinstance(event, ToolCallEvent) for event in events):
        caps.tools = True
        return notes
    if error is not None and _mentions(error, TOOL_DENIED_HINTS):
        caps.tools = False
        notes.append("cap.probe.tools.denied")
        return notes
    if any(isinstance(event, Delta) for event in events):
        # стрим есть, но вызова нет: сервер просто проигнорировал tools
        caps.tools = False
        notes.append("cap.probe.tools.ignored")
        return notes
    notes.append("cap.probe.tools.unknown")
    return notes


def _apply_json(
    caps: Capabilities, events: list[ProviderEvent], error: ProviderError | None
) -> list[str]:
    notes: list[str] = []
    if error is not None and _mentions(error, JSON_DENIED_HINTS):
        caps.json_schema = False
        notes.append("cap.probe.json.denied")
        return notes
    if events:
        # сервер принял ``response_format`` без ошибки — это косвенный признак:
        # при ``max_tokens=1`` тело ещё не разбирается как валидный JSON (§19.9)
        caps.json_schema = True
        notes.append("cap.probe.json.accepted")
    else:
        notes.append("cap.probe.json.unknown")
    return notes


def _apply_stream(caps: Capabilities, events: list[ProviderEvent]) -> None:
    if any(isinstance(event, Delta) for event in events):
        caps.stream = True


def _mentions(error: ProviderError, hints: tuple[str, ...]) -> bool:
    text = f"{error.detail} {error.i18n_key}".lower()
    return any(hint in text for hint in hints)


async def _probe_pair(
    provider: Any, model: str, timeout_s: float
) -> tuple[list[ProviderEvent], ProviderError | None, list[ProviderEvent], ProviderError | None]:
    """Две независимые пробы одним ``gather`` (скилл async-gather).

    ``_collect`` сам превращает исключения в данные, поэтому ``gather`` без
    ``return_exceptions``: перехватывать здесь было бы нечего.
    """
    tools, structured = await asyncio.gather(
        _collect(provider, _probe_request(model, with_tools=True, with_schema=False), timeout_s),
        _collect(provider, _probe_request(model, with_tools=False, with_schema=True), timeout_s),
    )
    tool_events, tool_error = tools
    json_events, json_error = structured
    return tool_events, tool_error, json_events, json_error


async def probe(
    provider: Any,
    *,
    model: str = "",
    cache: CapabilitiesCache | None = None,
    force: bool = False,
    clock: ProbeClock = time.time,
    timeout_s: float = PROBE_TIMEOUT_S,
) -> ProbeResult:
    """Определить возможности профиля+модели (ТЗ §4.4).

    Args:
        provider: адаптер (``LLMProvider``).
        model: модель; пусто — значение профиля.
        cache: хранилище результатов; ``None`` — без кэша.
        force: игнорировать кэш (``doctor --probe``).
        clock: источник времени для TTL.
        timeout_s: лимит одного пробного запроса.

    Returns:
        :class:`ProbeResult` — никогда не бросает исключение.
    """
    target = model or getattr(provider, "default_model", "") or ""
    key = cache_key(getattr(provider, "name", "default"), target)
    cached = cache.get(key) if cache is not None else None
    if cached is not None and not force and cached.fresh(clock()):
        return ProbeResult(capabilities=cached.capabilities, ok=True, from_cache=True)

    base = (await provider.capabilities()).model_copy(deep=True)
    base.notes = list(base.notes)
    outcomes = await _probe_pair(provider, target, timeout_s)
    tool_events, tool_error, json_events, json_error = outcomes

    notes: list[str] = []
    ok = True
    if tool_error is not None and json_error is not None and not tool_events and not json_events:
        ok = False
        notes.append("cap.probe.failed")
    else:
        _apply_stream(base, list(tool_events) + list(json_events))
        notes.extend(_apply_tools(base, list(tool_events), tool_error))
        notes.extend(_apply_json(base, list(json_events), json_error))
    base.source = "probe" if ok else base.source
    base.probed_at = str(int(clock()))
    base.notes = [*base.notes, *notes]
    if cache is not None:
        cache.set(key, CachedCapabilities(capabilities=base, stored_at=clock()))
    return ProbeResult(
        capabilities=base,
        ok=ok,
        notes=notes,
        error=tool_error if tool_error is not None else json_error,
    )


__all__ = [
    "PROBE_TIMEOUT_S",
    "PROBE_TOOL_NAME",
    "PROBE_TTL_S",
    "CachedCapabilities",
    "CapabilitiesCache",
    "MemoryCache",
    "ProbeResult",
    "SettingCache",
    "SettingStore",
    "cache_key",
    "probe",
]
