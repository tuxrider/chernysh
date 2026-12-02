"""OpenAI-совместимый провайдер, ``kind="openai"`` (ТЗ §4.3).

Обслуживает любой сервер с ``POST {base_url}/chat/completions``: Ollama
(``/v1``), LM Studio, llama.cpp server, vLLM, SGLang, OpenRouter, DeepSeek,
корпоративные шлюзы. Никаких SDK — только ``httpx``: SDK тянут свои схемы и
ломают таймауты и отмену (ТЗ §4.3).

Ядро не знает об этом адаптере (ТЗ §17.12): различия — только здесь и в
:class:`Capabilities`.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from .. import __version__
from ..config import OPENAI_DEFAULT_BASE_URL, ProviderProfile
from .provider import (
    Capabilities,
    ChatRequest,
    Delta,
    Finish,
    Message,
    ProviderError,
    ProviderEvent,
    Reasoning,
    RetryPolicy,
    ToolCall,
    ToolCallEvent,
    ToolSpec,
    Usage,
    as_list,
    error_from_status,
    network_error,
    normalize_finish,
)
from .sse import SSEMessage, iter_sse

CHAT_PATH = "/chat/completions"
MODELS_PATH = "/models"
#: сервер ответил 400 на ``max_tokens`` — переходим на новое имя (ТЗ §4.3)
MAX_COMPLETION_TOKENS_HINT = "max_completion_tokens"
#: ключи «ходячей» аргументации у разных рантаймов (§4.3, §19.8)
REASONING_KEYS = ("reasoning_content", "reasoning", "reasoning_text")
DATA_URI_LIMIT_BYTES = 10 * 1024 * 1024


@dataclass(slots=True)
class _HttpStatus(Exception):
    """Не-2xx ответ, тело прочитано и распознано."""

    status: int
    body: dict[str, Any]
    retry_after: str | None = None

    @classmethod
    def from_response(cls, response: httpx.Response, body: dict[str, Any]) -> _HttpStatus:
        return cls(
            status=response.status_code,
            body=body,
            retry_after=response.headers.get("Retry-After"),
        )


@dataclass(slots=True)
class _PartialCall:
    """Фрагмент ``delta.tool_calls`` с одним ``index`` (§4.3)."""

    id: str = ""
    name: str = ""
    arguments: list[str] = field(default_factory=list)

    def merge(self, fragment: dict[str, Any]) -> None:
        """Склеить фрагмент: ``id`` — из первого, ``arguments`` — конкатенацией (§4.3)."""
        for key in ("id", "call_id"):
            value = fragment.get(key)
            if isinstance(value, str) and value and not self.id:
                self.id = value  # id живёт на уровне фрагмента, не в ``function``
        call = fragment.get("function")
        if not isinstance(call, dict):
            call = fragment
        name = call.get("name")
        if isinstance(name, str) and name and not self.name:
            self.name = name  # имя — из первого фрагмента
        args = call.get("arguments")
        if isinstance(args, str):
            self.arguments.append(args)
        elif isinstance(args, dict):
            self.arguments.append(json.dumps(args, ensure_ascii=False))

    def build(self) -> ToolCall | None:
        if not self.name:
            return None
        raw = "".join(self.arguments)
        return ToolCall(id=self.id, name=self.name, arguments=_parse_args(raw), raw_arguments=raw)


def _parse_args(raw: str) -> dict[str, Any]:
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


@dataclass(slots=True)
class OpenAIStreamParser:
    """Разбор SSE-потока ``chat/completions`` в ``ProviderEvent``.

    Толерантность (ТЗ §18): ``delta.content`` может быть ``null``; ``[DONE]``
    может отсутствовать; чанки рвутся посреди поля; сервер может не прислать
    ``usage``. Всё это не должно ронять стрим, но счётчик ``dropped`` остаётся.
    """

    finished: bool = False
    calls: dict[int, _PartialCall] = field(default_factory=dict)
    pending_reason: str = ""
    text_chars: int = 0
    saw_usage: bool = False
    dropped: int = 0

    def feed(self, message: SSEMessage) -> list[ProviderEvent]:
        if message.is_done:
            return self.finalize("[DONE]")
        payload = _load_json(message.data)
        if not isinstance(payload, dict):
            self.dropped += 1
            return []
        events: list[ProviderEvent] = []
        for choice in _choices(payload):
            events.extend(self.feed_choice(choice))
        events.extend(self._feed_usage(payload))
        return events

    def feed_choice(self, choice: dict[str, Any]) -> list[ProviderEvent]:
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            # сервер вернул готовое сообщение вместо дельты
            message = choice.get("message")
            delta = {"content": message.get("content")} if isinstance(message, dict) else None
        events = self.feed_delta(delta) if delta else []
        reason = choice.get("finish_reason")
        if reason:
            # ``finish_reason`` часто приходит в одном чанке с последним токеном,
            # а чанк с ``usage`` — уже после него: закрываем поток не здесь (§6.1)
            self.note_finish(str(reason))
        return events

    def feed_delta(self, delta: dict[str, Any]) -> list[ProviderEvent]:
        events: list[ProviderEvent] = []
        content = delta.get("content")
        if isinstance(content, str) and content:
            self.text_chars += len(content)
            events.append(Delta(text=content))
        elif content is not None and not isinstance(content, str):
            self.dropped += 1
        for key in REASONING_KEYS:
            chunk = delta.get(key)
            if isinstance(chunk, str) and chunk:
                events.append(Reasoning(text=chunk))
        fragments = delta.get("tool_calls")
        if isinstance(fragments, list):
            self._collect(fragments)
        return events

    def _collect(self, fragments: list[Any]) -> None:
        for position, fragment in enumerate(fragments):
            if not isinstance(fragment, dict):
                self.dropped += 1
                continue
            index = fragment.get("index")
            slot = int(index) if isinstance(index, int) else position
            self.calls.setdefault(slot, _PartialCall()).merge(fragment)

    def _feed_usage(self, payload: dict[str, Any]) -> list[ProviderEvent]:
        usage = payload.get("usage")
        if not isinstance(usage, dict):
            return []
        prompt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        completion = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        total = int(usage.get("total_tokens") or prompt + completion)
        self.saw_usage = True
        return [Usage(prompt=prompt, completion=completion, total=total)]

    def feed_usage(self, payload: dict[str, Any]) -> list[ProviderEvent]:
        return self._feed_usage(payload)

    def note_finish(self, raw: str) -> None:
        self.pending_reason = raw

    def finalize(self, raw: str = "") -> list[ProviderEvent]:
        """Закрыть поток: вызовы инструментов, затем ``finish``.

        Событие ``tool_call`` испускается только здесь — частичные вызовы наружу
        не отдаются (ТЗ §4.3).
        """
        if self.finished:
            return []
        self.finished = True
        reason, source = normalize_finish(self.pending_reason or raw or "stop")
        events: list[ProviderEvent] = []
        built = [call for call in (slot.build() for slot in self.calls.values()) if call]
        if reason == "tool_calls":
            events = [ToolCallEvent(call=call) for call in built]
        elif built:
            # сервер обещал вызов, но не поставил finish_reason=tool_calls:
            # выполнять догадку нельзя (§7), событие уходит в счётчик потерь
            self.dropped += len(built)
        if reason == "tool_calls" and not events:
            reason = "error"
        events.append(Finish(reason=reason, raw=self.pending_reason or source or raw))
        if not self.saw_usage:
            events.insert(
                len(events) - 1 if reason != "error" else 0,
                Usage(
                    prompt=0,
                    completion=estimate_tokens_from_chars(self.text_chars),
                    total=estimate_tokens_from_chars(self.text_chars),
                    estimated=True,
                ),
            )
        return events


def estimate_tokens_from_chars(chars: int) -> int:
    """Грубая оценка ``len(text) // 4`` для случая «провайдер не отдал usage» (§4.3)."""
    return max(0, chars // 4)


def _load_json(text: str) -> Any:
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None


def _choices(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw = payload.get("choices")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


class OpenAICompatProvider:
    """Клиент любого OpenAI-совместимого сервера (ТЗ §4.3)."""

    kind = "openai"

    def __init__(
        self,
        *,
        name: str,
        profile: ProviderProfile,
        secret: str = "",
        capabilities: Capabilities | None = None,
        client: httpx.AsyncClient | None = None,
        timeouts: Any = None,
        retry: RetryPolicy | None = None,
        clock: Callable[[], float] = time.time,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: Callable[[], float] = random.random,
    ) -> None:
        """Собрать клиент.

        Args:
            name: имя профиля (запись keyring ``chernysh:<name>``).
            profile: ``base_url``, ``model``, ``headers``, ``supports``, таймауты.
            secret: API-ключ; пустой — запрос без ``Authorization`` (локальный сервер).
            capabilities: из кэша пробы; ``None`` — дефолты (§4.4).
            client: готовый ``httpx.AsyncClient`` для тестов.
            timeouts: ``httpx.Timeout`` или число секунд.
            retry: политика повторов: у OpenAI-адаптера на ``5xx`` один (§4.3).
            clock: источник времени.
            sleeper: паузы ретраев.
            rng: джиттер.
        """
        self.name = name
        self.profile = profile
        self.secret = secret
        self.last_drop_count = 0
        self._clock = clock
        self._sleep = sleeper
        self._rng = rng
        self._retry = retry or RetryPolicy(server=1)
        self._timeouts = timeouts
        self._external_client = client
        self._client: httpx.AsyncClient | None = client
        self._caps = capabilities or self._default_capabilities()
        self._idle_s = float(profile.timeout_s) / 6 if profile.timeout_s else 30.0

    # --- базовые свойства --------------------------------------------------

    @property
    def base_url(self) -> str:
        return (self.profile.base_url or OPENAI_DEFAULT_BASE_URL).rstrip("/")

    @property
    def default_model(self) -> str:
        return self.profile.model or ""

    async def capabilities(self) -> Capabilities:
        return self._caps

    def set_capabilities(self, caps: Capabilities) -> None:
        self._caps = caps

    def _default_capabilities(self) -> Capabilities:
        """До пробы: стрим ожидаем, tools/json — только если их задал профиль (§4.4)."""
        return Capabilities(
            stream=True,
            tools=bool("tools" in self.profile.supports),
            json_schema=bool("json_schema" in self.profile.supports),
            reasoning=bool("reasoning" in self.profile.supports),
            token_count=False,  # эндпоинта нет → оценка len//4
            images=True,
            files=False,
            parallel_tool_calls=False,  # по умолчанию выключено (§4.4)
            source="config" if self.profile.supports else "default",
        )

    # --- эндпоинты ---------------------------------------------------------

    async def models(self) -> list[str]:
        """``GET /models`` → ``data[].id``; недоступный эндпоинт — пустой список (§4.3)."""
        try:
            data = await self._get_json(MODELS_PATH)
        except ProviderError:
            return []
        return [
            str(item["id"])
            for item in as_list(data, "data")
            if isinstance(item, dict) and "id" in item
        ]

    async def count_tokens(self, messages: list[Message]) -> int | None:
        """У OpenAI-совместимых серверов нет счётчика токенов → ``None`` = оценка (§4.4)."""
        return None

    async def chat(self, req: ChatRequest) -> AsyncIterator[ProviderEvent]:
        """Стрим ``chat/completions`` с ретраями и терпимостью к нарушениям спеки.

        Args:
            req: запрос; ``tools`` игнорируются, если возможностей нет (§4.4).

        Yields:
            ``ProviderEvent``: дельты, рассуждения, usage, вызовы, finish.

        Raises:
            ProviderError: исчерпанные повторы или невосстановимая ошибка.
        """
        if not self._caps.stream or not req.stream:
            async for event in self._chat_json(req):
                yield event
            return
        parser = OpenAIStreamParser()
        attempts = 0
        while True:
            emitted = 0
            try:
                async for event in self._stream_once(req, parser):
                    emitted += 1
                    yield event
                self.last_drop_count = parser.dropped
                return
            except _HttpStatus as http_error:
                if self._rejects_tools(http_error, req):
                    # сервер без tools: деградация в режим диалога, а не падение (§4.4, §14)
                    self._caps.tools = False
                    self._caps.notes.append("cap.probe.tools.denied")
                    req = req.model_copy(update={"tools": []})
                    continue
                error = self._map_http(http_error)
                if self._should_switch_max_tokens(http_error, req):
                    self.profile.use_max_completion_tokens = True
                    continue
                if emitted or not error.retryable or attempts >= error.retry_attempts:
                    raise error from http_error
                attempts += 1
                await self._sleep(self._backoff(attempts, error))
            except httpx.HTTPError as exc:
                error = network_error(type(exc).__name__, policy=self._retry)
                if emitted or attempts >= error.retry_attempts:
                    raise error from exc
                attempts += 1
                await self._sleep(self._backoff(attempts, error))

    def _rejects_tools(self, error: _HttpStatus, req: ChatRequest) -> bool:
        """400 с жалобой на tools/functions при запрошенных инструментах (§4.4)."""
        if error.status != 400 or not req.tools:
            return False
        text = json.dumps(error.body, ensure_ascii=False).lower()
        return "tool" in text or "function" in text

    def _should_switch_max_tokens(self, error: _HttpStatus, req: ChatRequest) -> bool:
        """400 с упоминанием ``max_completion_tokens`` → повторить с новым именем (§4.3)."""
        if error.status != 400 or self.profile.use_max_completion_tokens:
            return False
        text = json.dumps(error.body, ensure_ascii=False).lower()
        return MAX_COMPLETION_TOKENS_HINT in text and req.max_tokens is not None

    async def _stream_once(
        self, req: ChatRequest, parser: OpenAIStreamParser
    ) -> AsyncIterator[ProviderEvent]:
        client = await self._get_client()
        request = client.build_request(
            "POST", CHAT_PATH, json=self._payload(req), headers=self._headers()
        )
        response = await client.send(request, stream=True)
        try:
            if response.status_code >= 400:
                raise _HttpStatus.from_response(response, await _error_body(response))
            content_type = response.headers.get("content-type", "")
            if "application/json" in content_type and "event-stream" not in content_type:
                # сервер проигнорировал stream: целый JSON — не ошибка (§4.3)
                # сервер проигнорировал stream: целый JSON — не ошибка (§4.3)
                raw = await response.aread()
                parsed = _load_json(raw.decode("utf-8", errors="replace"))
                async for event in self._events_from_json(parsed):
                    yield event
                return
            messages = iter_sse(response.aiter_lines(), idle_timeout_s=self._idle_s)
            async for message in messages:
                for event in parser.feed(message):
                    yield event
                if message.is_done:
                    break
            for event in parser.finalize():
                yield event
        finally:
            await response.aclose()

    async def _events_from_json(self, data: Any) -> AsyncIterator[ProviderEvent]:
        parser = OpenAIStreamParser()
        if isinstance(data, dict):
            for choice in _choices(data):
                for event in parser.feed_choice(choice):
                    yield event
            for event in parser.feed_usage(data):
                yield event
        for event in parser.finalize():
            yield event

    async def _chat_json(self, req: ChatRequest) -> AsyncIterator[ProviderEvent]:
        payload = self._payload(req)
        payload["stream"] = False
        data = await self._post_json(CHAT_PATH, payload)
        async for event in self._events_from_json(data):
            yield event

    # --- тело запроса ------------------------------------------------------

    def _payload(self, req: ChatRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": req.model or self.default_model,
            "messages": [_openai_message(message) for message in req.messages],
            "stream": req.stream,
            "stream_options": {"include_usage": True},
        }
        if req.temperature is not None:
            body["temperature"] = req.temperature
        if req.top_p is not None:
            body["top_p"] = req.top_p
        if req.max_tokens is not None:
            switch = self.profile.use_max_completion_tokens
            key = "max_completion_tokens" if switch else "max_tokens"
            body[key] = req.max_tokens
        if req.tools and self._caps.tools:
            body["tools"] = [_openai_tool(spec) for spec in req.tools]
            body["tool_choice"] = "auto"
        response_format = self._response_format(req)
        if response_format:
            body["response_format"] = response_format
        return body

    def _response_format(self, req: ChatRequest) -> dict[str, Any] | None:
        """json_schema → json_object → ничего: выбор по возможностям, не по догадке (§4.3)."""
        if not req.response_schema:
            return None
        if self._caps.json_schema:
            return {
                "type": "json_schema",
                "json_schema": {
                    "name": req.response_schema_name,
                    "schema": req.response_schema,
                    "strict": True,
                },
            }
        return {"type": "json_object"}

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "text/event-stream, application/json",
            "Content-Type": "application/json",
            "X-Request-ID": str(uuid.uuid4()),
            "User-Agent": f"chernysh/{__version__}",
        }
        headers.update(self.profile.headers)
        if self.secret:
            headers["Authorization"] = f"Bearer {self.secret}"
        return headers

    def _map_http(self, error: _HttpStatus) -> ProviderError:
        return error_from_status(
            error.status,
            body=error.body,
            retry_after=error.retry_after,
            hint_key="error.hint.openai_401" if error.status == 401 else None,
            server_attempts=self._retry.server,
        )

    def _backoff(self, attempt: int, error: ProviderError) -> float:
        if error.retry_in_s is not None:
            return error.retry_in_s
        index = min(attempt, len(self._retry.backoff_s)) - 1
        return self._retry.backoff_s[max(0, index)] + self._rng() * self._retry.jitter_ms / 1000.0

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url, timeout=self._timeouts or httpx.Timeout(180.0, connect=10.0)
            )
        return self._client

    async def _get_json(self, path: str) -> dict[str, Any]:
        client = await self._get_client()
        try:
            response = await client.get(path, headers=self._headers())
        except httpx.HTTPError as exc:
            raise network_error(type(exc).__name__, policy=self._retry) from exc
        return self._checked(response)

    async def _post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        client = await self._get_client()
        try:
            response = await client.post(path, json=payload, headers=self._headers())
        except httpx.HTTPError as exc:
            raise network_error(type(exc).__name__, policy=self._retry) from exc
        return self._checked(response)

    def _checked(self, response: httpx.Response) -> dict[str, Any]:
        body = _load_json(response.text)
        data = body if isinstance(body, dict) else {}
        if response.status_code >= 400:
            raise self._map_http(_HttpStatus.from_response(response, data))
        return data

    async def aclose(self) -> None:
        if self._client is not None and self._client is not self._external_client:
            await self._client.aclose()
        self._client = self._external_client


# --- маппинг сообщений --------------------------------------------------------


def _openai_message(message: Message) -> dict[str, Any]:
    if message.role == "tool":
        return {
            "role": "tool",
            "tool_call_id": message.tool_call_id or "",
            "content": message.content,
        }
    if not message.files:
        payload: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.tool_calls:
            payload["tool_calls"] = [
                {
                    "id": call.id or f"call_{index}",
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(call.arguments, ensure_ascii=False),
                    },
                }
                for index, call in enumerate(message.tool_calls)
            ]
        if message.name:
            payload["name"] = message.name
        return payload
    content: list[dict[str, Any]] = []
    if message.content:
        content.append({"type": "text", "text": message.content})
    content.extend({"type": "image_url", "image_url": {"url": ref}} for ref in message.files)
    return {"role": message.role, "content": content}


def _openai_tool(spec: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
        },
    }


async def _error_body(response: httpx.Response) -> dict[str, Any]:
    try:
        raw = await response.aread()
    except httpx.HTTPError as exc:  # сеть умерла при чтении тела ошибки
        raise network_error(type(exc).__name__, policy=RetryPolicy()) from exc
    parsed = _load_json(raw.decode("utf-8", errors="replace"))
    return parsed if isinstance(parsed, dict) else {}


__all__ = [
    "CHAT_PATH",
    "DATA_URI_LIMIT_BYTES",
    "MAX_COMPLETION_TOKENS_HINT",
    "OpenAICompatProvider",
    "OpenAIStreamParser",
    "estimate_tokens_from_chars",
]
