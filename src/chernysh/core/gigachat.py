"""Провайдер GigaChat, ``kind="gigachat"`` (ТЗ §4.1, §4.2).

Факты взяты из ``api.yml`` без додумывания (ТЗ §17.9): OAuth ``POST
/api/v2/oauth`` с ``RqUID`` и ``Authorization: Basic``, чат v1
``/v1/chat/completions`` (SSE с ``data: [DONE]``), чат v2
``/v2/chat/completions`` (SSE ``response.message.delta`` / ``response.message.done``,
без ``[DONE]``), ``/tokens/count``, ``/models``, ``/balance``.

Расхождения спецификации с ТЗ зафиксированы в ``docs/adr/0001`` и ``docs/adr/0003``:
``expires_at`` встречается и в секундах, и в миллисекундах; ``update_interval`` в
секундах (ТЗ §4.2 говорит о миллисекундах); ``function_call.arguments`` — объектом.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .. import __version__
from ..config import GIGACHAT_API_BASE, GIGACHAT_AUTH_BASE, ProviderProfile
from .provider import (
    Capabilities,
    ChatRequest,
    Delta,
    Finish,
    Message,
    ProviderError,
    ProviderEvent,
    RetryPolicy,
    TimeoutPolicy,
    ToolCall,
    ToolCallEvent,
    ToolSpec,
    Usage,
    as_list,
    error_from_status,
    extract_error_message,
    network_error,
    normalize_finish,
)
from .sse import SSEMessage, iter_sse

AUTH_PATH = "/api/v2/oauth"
V1_CHAT_PATH = "/v1/chat/completions"
V2_CHAT_PATH = "/v2/chat/completions"
TOKEN_REFRESH_MARGIN_S = 300.0
#: ``expires_at`` больше порога — это миллисекунды (ADR-0001)
MS_EPOCH_THRESHOLD = 100_000_000_000
#: v2 по умолчанию для этих моделей (ТЗ §4.2)
V2_MODEL_PREFIXES = ("GigaChat-2", "GigaChat-3")
#: на этих кодах v2 считается недоступным и включается фолбэк на v1 (ТЗ §4.2)
PROTOCOL_FALLBACK_STATUSES = frozenset({404, 422})
#: запас, если OAuth не сообщил срок действия
TOKEN_LIFETIME_FALLBACK_S = 1800.0


@dataclass(slots=True)
class TokenState:
    """Пара ``access_token`` + срок действия в epoch-секундах."""

    access_token: str
    expires_at_s: float

    def valid(self, now: float, margin_s: float = TOKEN_REFRESH_MARGIN_S) -> bool:
        """Токен годен, если до истечения осталось больше запаса на refresh."""
        return self.expires_at_s - now > margin_s


def normalize_expiry(raw: int | float) -> float:
    """``expires_at`` из ответа OAuth → epoch-секунды (ADR-0001)."""
    value = float(raw)
    return value / 1000.0 if value > MS_EPOCH_THRESHOLD else value


@dataclass(slots=True)
class _HttpStatus(Exception):
    """Внутренний сигнал: получен не-2xx, тело уже прочитано."""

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
class _ProtocolUnsupported(Exception):
    """Протокол не подходит — пора пробовать следующий (ТЗ §4.2)."""

    protocol: str


@dataclass(slots=True)
class StreamParser:
    """Разбор чанка одного из протоколов в ``ProviderEvent``.

    Поле ``dropped`` считает нераспознанные сообщения: расхождение реального API
    со спецификацией должно быть видно (ТЗ §17.11), а не проглочено молча.
    """

    protocol: str
    tool_name: str = ""
    tool_args: list[str] = field(default_factory=list)
    tool_args_object: dict[str, Any] = field(default_factory=dict)
    tool_state_id: str = ""
    dropped: int = 0
    text_chars: int = 0
    #: что уже отдано в стрим — нужно, чтобы `*.done` не повторил реплику (§8)
    emitted: str = ""
    saw_usage: bool = False
    finished: bool = False

    def feed(self, message: SSEMessage) -> list[ProviderEvent]:
        """Одно SSE-сообщение → список событий. Пустой список — не ошибка."""
        if message.is_done:
            # v1: [DONE] приходит после чанка с finish_reason — второй Finish не нужен
            return [] if self.finished else [Finish(reason="stop", raw="[DONE]")]
        payload = _load_json(message.data)
        if not isinstance(payload, dict):
            if message.data.strip():
                self.dropped += 1
            return []
        if self.protocol == "v2":
            return self._feed_v2(message.event, payload)
        return self._feed_v1(payload)

    def finalize(self) -> list[ProviderEvent]:
        """Закрыть поток: собранный вызов функции и, если finish не пришёл, конец (§3).

        Обрыв SSE без `finish_reason` был бы молчанием: печатающий цикл ждёт `done`
        вечно, а терминал остаётся без ввода (§11, §18).
        """
        events: list[ProviderEvent] = []
        call = self.pending_call()
        if call:
            events.append(ToolCallEvent(call=call))
        if not self.finished:
            self.finished = True
            events.append(Finish(reason="stop", raw="closed"))
        return events

    def pending_call(self) -> ToolCall | None:
        if not self.tool_name:
            return None
        return ToolCall(
            id=self.tool_state_id,
            name=self.tool_name,
            arguments=self._arguments(),
            raw_arguments="".join(self.tool_args),
        )

    def _arguments(self) -> dict[str, Any]:
        if self.tool_args_object:
            return dict(self.tool_args_object)
        raw = "".join(self.tool_args)
        if not raw.strip():
            return {}
        parsed = _load_json(raw)
        return parsed if isinstance(parsed, dict) else {}

    def _feed_v1(self, payload: dict[str, Any]) -> list[ProviderEvent]:
        events: list[ProviderEvent] = []
        reasons: list[str] = []
        for choice in _choices(payload):
            events.extend(self.feed_delta(choice.get("delta")))
            reason = choice.get("finish_reason")
            if reason:
                reasons.append(str(reason))
        # порядок канонический: дельты → usage → done (ТЗ §6.1, контрактный тест §14)
        events.extend(self.usage_events(payload))
        for reason in reasons:
            events.extend(self.finish(reason, payload))
        return events

    def _feed_v2(self, event_name: str, payload: dict[str, Any]) -> list[ProviderEvent]:
        if event_name.startswith("response.tool."):
            return self.feed_builtin_tool(event_name, payload)
        events: list[ProviderEvent] = []
        reason = payload.get("finish_reason") or _first_finish_reason(payload)
        final = event_name.endswith(".done")
        for source in _v2_parts(payload):
            if final and _already_said(source, self.emitted):
                # `done` повторил сказанное: вторая озвучка той же фразы — хуже, чем тишина
                continue
            events.extend(self.feed_delta(source))
        events.extend(self.usage_events(payload))
        if reason:
            events.extend(self.finish(str(reason), payload))
        return events

    def feed_builtin_tool(self, event_name: str, payload: dict[str, Any]) -> list[ProviderEvent]:
        """Встроенные функции (``image_generate`` и пр.) — в «Ход работы».

        Точная форма поля в ``api.yml`` не описана (ТЗ §19.2), поэтому имена
        читаются из нескольких вероятных ключей; несовпадение попадает в
        ``dropped`` и озвучивается как «неизвестное событие» только в логе.
        """
        tool = payload.get("tool") or payload.get("function_call") or payload
        if not isinstance(tool, dict):
            self.dropped += 1
            return []
        if event_name.endswith("in_progress"):
            return []
        name = str(tool.get("name") or tool.get("function_name") or event_name)
        args = tool.get("arguments") or tool.get("params") or {}
        return [
            ToolCallEvent(
                call=ToolCall(
                    id=str(tool.get("id") or tool.get("tool_state_id") or ""),
                    name=name,
                    arguments=args if isinstance(args, dict) else {},
                )
            )
        ]

    def feed_delta(self, delta: Any) -> list[ProviderEvent]:
        if not isinstance(delta, dict):
            return []
        events = self.feed_content(delta.get("content"))
        call = delta.get("function_call") or delta.get("tool_call")
        if isinstance(call, dict):
            self.feed_call(call)
        return events

    def feed_content(self, content: Any) -> list[ProviderEvent]:
        if content is None:
            return []
        if isinstance(content, str):
            if not content:
                return []
            self.text_chars += len(content)
            self.emitted += content
            return [Delta(text=content)]
        if isinstance(content, list):
            events: list[ProviderEvent] = []
            for part in content:
                if not isinstance(part, dict):
                    self.dropped += 1
                    continue
                text = part.get("text")
                if isinstance(text, str) and text:
                    self.text_chars += len(text)
                    self.emitted += text
                    events.append(Delta(text=text))
                call = part.get("function_call")
                if isinstance(call, dict):
                    self.feed_call(call)
            return events
        self.dropped += 1
        return []

    def feed_call(self, call: dict[str, Any]) -> None:
        """Накопить частичный вызов. Наружу — только после ``finish`` (§4.3)."""
        name = call.get("name")
        if isinstance(name, str) and name:
            self.tool_name = name
        state_id = call.get("id") or call.get("functions_state_id") or call.get("tool_state_id")
        if isinstance(state_id, str) and state_id:
            self.tool_state_id = state_id
        args = call.get("arguments")
        if isinstance(args, str):
            self.tool_args.append(args)
        elif isinstance(args, dict):
            self.tool_args_object.update(args)

    def finish(self, raw: str, payload: dict[str, Any]) -> list[ProviderEvent]:
        reason, _ = normalize_finish(raw)
        if self.finished:
            return []
        self.finished = True
        events: list[ProviderEvent] = self.finalize()
        if reason == "error":
            raise ProviderError(
                "server",
                i18n_key="error.internal.spoken",
                detail=extract_error_message(payload) or raw,
            )
        return [*events, Finish(reason=reason, raw=raw)]

    def usage_events(self, payload: dict[str, Any]) -> list[ProviderEvent]:
        usage = payload.get("usage")
        if not isinstance(usage, dict):
            return []
        prompt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        completion = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        total = int(usage.get("total_tokens") or prompt + completion)
        self.saw_usage = True
        return [Usage(prompt=prompt, completion=completion, total=total)]


class GigaChatProvider:
    """Клиент GigaChat: токен, чат v1/v2, count_tokens, отмена (ТЗ §4.2)."""

    kind = "gigachat"

    def __init__(
        self,
        *,
        name: str,
        profile: ProviderProfile,
        secret: str = "",
        capabilities: Capabilities | None = None,
        client: httpx.AsyncClient | None = None,
        ca_bundle: Path | None = None,
        timeouts: TimeoutPolicy | None = None,
        retry: RetryPolicy | None = None,
        clock: Callable[[], float] = time.time,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: Callable[[], float] = random.random,
    ) -> None:
        """Собрать клиент.

        Args:
            name: имя профиля из конфига (для keyring и статус-бара).
            profile: параметры профиля (model, scope, protocol, update_interval…).
            secret: ключ авторизации — base64 от ``client_id:client_secret``.
            capabilities: возможности из кэша пробы; ``None`` — дефолты протокола.
            client: готовый ``httpx.AsyncClient`` — тесты подменяют транспортом.
            ca_bundle: путь к CA; ``None`` — системное хранилище.
            timeouts: таймауты (§4.2).
            retry: политика повторов.
            clock: источник времени, подменяется в тестах refresh.
            sleeper: источник пауз для ретраев.
            rng: источник джиттера.
        """
        self.name = name
        self.profile = profile
        self.secret = secret
        self.last_drop_count = 0
        self._token: TokenState | None = None
        self._token_lock = asyncio.Lock()
        self._clock = clock
        self._sleep = sleeper
        self._rng = rng
        self._timeouts = timeouts or TimeoutPolicy()
        self._retry = retry or RetryPolicy()
        self._ca_bundle = ca_bundle
        self._external_client = client
        self._client: httpx.AsyncClient | None = client
        self._protocol: str | None = None
        self._caps = capabilities or self._default_capabilities()

    # --- возможности -------------------------------------------------------

    @property
    def api_base(self) -> str:
        return (self.profile.base_url or GIGACHAT_API_BASE).rstrip("/")

    @property
    def auth_base(self) -> str:
        return GIGACHAT_AUTH_BASE

    @property
    def default_model(self) -> str:
        return self.profile.model or "GigaChat-2"

    async def capabilities(self) -> Capabilities:
        """Возможности профиля: из кэша пробы либо из дефолтов протокола (§4.4)."""
        return self._caps

    def set_capabilities(self, caps: Capabilities) -> None:
        self._caps = caps

    def _default_capabilities(self) -> Capabilities:
        model = self.profile.model or ""
        return Capabilities(
            stream=True,
            tools=True,
            parallel_tool_calls=model.startswith("GigaChat-3"),
            json_schema=True,
            reasoning=False,  # полей reasoning в api.yml нет (§4.1)
            images=True,
            files=True,
            token_count=True,
            source="default",
        )

    # --- токен -------------------------------------------------------------

    async def access_token(self, *, force: bool = False) -> str:
        """Единый токен процесса с single-flight и запасом на refresh (§4.2).

        Args:
            force: сбросить кэш и взять новый токен — реакция на ``401``.

        Returns:
            ``access_token`` для заголовка ``Authorization: Bearer``.

        Raises:
            ProviderError: нет секретов, отказ эндпоинта авторизации, сеть.
        """
        cached = self._token
        if cached is not None and not force and cached.valid(self._clock()):
            return cached.access_token
        async with self._token_lock:
            cached = self._token
            if cached is not None and not force and cached.valid(self._clock()):
                return cached.access_token
            self._token = await self._fetch_token()
            return self._token.access_token

    def expire_token(self) -> None:
        """Подменить истечение (тест §14 «истёкший токен обновляется незаметно»)."""
        if self._token is not None:
            self._token = TokenState(
                access_token=self._token.access_token, expires_at_s=self._clock()
            )

    def token_ttl(self) -> float | None:
        """Сколько секунд осталось живому токену; ``None`` — токена нет."""
        if self._token is None:
            return None
        return max(0.0, self._token.expires_at_s - self._clock())

    def token_state(self) -> TokenState | None:
        """Текущий токен (для ``doctor`` и тестов refresh); ``None`` — ещё не получен."""
        return self._token

    async def _fetch_token(self) -> TokenState:
        if not self.secret:
            raise ProviderError("auth", i18n_key="error.auth.spoken", detail="no credentials")
        client = await self._get_client()
        headers = {
            "Authorization": f"Basic {self.secret}",
            "RqUID": str(uuid.uuid4()),
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            **self._common_headers(),
        }
        try:
            response = await client.post(
                f"{self.auth_base}{AUTH_PATH}",
                data={"scope": self.profile.scope},
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise network_error(exc, policy=self._retry) from exc
        body = _json_body(response)
        if response.status_code >= 400:
            raise self._map_http(_HttpStatus.from_response(response, body))
        token = str(body.get("access_token") or "")
        if not token:
            raise ProviderError(
                "auth", i18n_key="error.auth.spoken", detail="empty access_token in response"
            )
        return TokenState(
            access_token=token,
            expires_at_s=_expiry_seconds(body, self._clock()),
        )

    # --- простые эндпоинты -------------------------------------------------

    async def models(self) -> list[str]:
        """``GET /models`` → id моделей; недоступный эндпоинт = пустой список (§4.3)."""
        data = await self._get_any("/models")
        if not isinstance(data, dict):
            return []
        return [
            str(item["id"])
            for item in as_list(data, "data")
            if isinstance(item, dict) and "id" in item
        ]

    async def balance(self) -> int | None:
        """``GET /balance`` → суммарный остаток токенов или ``None``."""
        data = await self._get_any("/balance")
        if not isinstance(data, dict):
            return None
        entries = as_list(data, "balance")
        return sum(int(item.get("value", 0)) for item in entries if isinstance(item, dict))

    async def count_tokens(self, messages: list[Message]) -> int | None:
        """``POST /tokens/count`` (ТЗ §4.4). ``None`` — считать нечем или сервер молчит.

        Ответ по спеке — массив объектов ``{object, tokens, characters}``;
        встречается и обёртка ``{data: [...]}`` — принимаем оба варианта.
        """
        texts = [message.content for message in messages if message.content]
        if not texts:
            return None
        body = {"model": self.default_model, "input": texts}
        payload = await self._post_any("/tokens/count", body)
        items: list[Any] = []
        if isinstance(payload, list):
            items = payload
        elif isinstance(payload, dict):
            items = as_list(payload, "data") or as_list(payload, "tokens")
        total = sum(int(item.get("tokens", 0)) for item in items if isinstance(item, dict))
        return total or None

    # --- чат ---------------------------------------------------------------

    async def chat(self, req: ChatRequest) -> AsyncIterator[ProviderEvent]:
        """Стрим чата с автовыбором протокола и ретраями (ТЗ §4.2, §4.4).

        Повторы допустимы только до первого отданного события: продолжение
        оборванного стрима удвоило бы текст, поэтому после первой дельты ошибка
        уходит наружу и превращается в событие ``error``.

        Args:
            req: запрос с историей и инструментами.

        Yields:
            ``ProviderEvent`` выбранного протокола.

        Raises:
            ProviderError: невосстановимая ошибка или исчерпанные повторы.
        """
        if not self._caps.stream or not req.stream:
            async for event in self._chat_non_stream(req):
                yield event
            return
        for protocol in self._protocols_to_try():
            try:
                async for event in self._stream_attempt(req, protocol):
                    yield event
                self._protocol = protocol
                return
            except _ProtocolUnsupported:  # noqa: S112 - логировать нечего: это штатный
                continue  # фолбэк v2→v1, следующий протокол в этом же цикле
        raise ProviderError(
            "validation",
            i18n_key="error.model_unavailable.spoken",
            detail="no usable protocol",
        )

    def _protocols_to_try(self) -> list[str]:
        configured = self.profile.protocol
        if configured in ("v1", "v2"):
            return [configured]
        if self._protocol in ("v1", "v2"):
            return [self._protocol]
        preferred = "v2" if self.default_model.startswith(V2_MODEL_PREFIXES) else "v1"
        other = "v1" if preferred == "v2" else "v2"
        return [preferred, other]

    async def _stream_attempt(
        self, req: ChatRequest, protocol: str
    ) -> AsyncIterator[ProviderEvent]:
        path = V2_CHAT_PATH if protocol == "v2" else V1_CHAT_PATH
        payload = self._payload(req, protocol)
        parser = StreamParser(protocol=protocol)
        attempts = 0
        while True:
            emitted = 0
            try:
                async for event in self._stream_once(path, payload, parser):
                    emitted += 1
                    yield event
                self.last_drop_count = parser.dropped
                return
            except _HttpStatus as http_error:
                if self._needs_fallback(http_error, protocol, emitted, payload):
                    raise _ProtocolUnsupported(protocol) from http_error
                error = self._map_http(http_error)
                if emitted or not error.retryable or attempts >= error.retry_attempts:
                    raise error from http_error
                attempts += 1
                await self._sleep(self._backoff(attempts, error))
            except httpx.HTTPError as exc:
                error = network_error(exc, policy=self._retry)
                if emitted or attempts >= error.retry_attempts:
                    raise error from exc
                attempts += 1
                await self._sleep(self._backoff(attempts, error))

    def _needs_fallback(
        self, error: _HttpStatus, protocol: str, emitted: int, payload: dict[str, Any]
    ) -> bool:
        """Запасной протокол — только когда v2 не понял запрос, а не его содержимое.

        422 на живой машине приходит и как «такого поля в v2 нет», и как «наш
        результат функции — не JSON» (ADR-0021). Второе запасным протоколом не
        лечится: в истории есть `function_call`/`function_result`, значит круг
        инструментов правильный и ошибку надо показать честно, а не прятать её за
        «Модель недоступна. Выберите другую».
        """
        if emitted or protocol != "v2" or self.profile.protocol != "auto":
            return False
        if error.status not in PROTOCOL_FALLBACK_STATUSES:
            return False
        return not _has_tool_history(payload)

    async def _stream_once(
        self, path: str, payload: dict[str, Any], parser: StreamParser
    ) -> AsyncIterator[ProviderEvent]:
        client = await self._get_client()
        for auth_attempt in (False, True):
            token = await self.access_token(force=auth_attempt)
            request = client.build_request("POST", path, json=payload, headers=self._headers(token))
            response = await client.send(request, stream=True)
            try:
                if response.status_code == 401 and not auth_attempt:
                    await response.aclose()
                    continue  # ровно один повтор после принудительного refresh (§4.2)
                if response.status_code >= 400:
                    body = await _error_body(response)
                    raise _HttpStatus.from_response(response, body)
                async for event in self._consume(response, parser):
                    yield event
                return
            finally:
                await response.aclose()

    async def _consume(
        self, response: httpx.Response, parser: StreamParser
    ) -> AsyncIterator[ProviderEvent]:
        messages = iter_sse(response.aiter_lines(), idle_timeout_s=self._timeouts.idle_s)
        async for message in messages:
            for event in parser.feed(message):
                if isinstance(event, Finish) and not parser.saw_usage:
                    yield estimate_usage(parser.text_chars)
                yield event
            if message.is_done:
                return
        if not parser.finished:
            # сервер закрыл поток без finish_reason: обрыв без конца стрима — худший
            # из вариантов, печатающий цикл остаётся ждать (§18, §3: `done` обязателен)
            if not parser.saw_usage:
                yield estimate_usage(parser.text_chars)
            for event in parser.finalize():
                yield event

    async def _chat_non_stream(self, req: ChatRequest) -> AsyncIterator[ProviderEvent]:
        """Фолбэк для сервера без стрима (§4.4) и явный режим ``stream=False``."""
        for protocol in self._protocols_to_try():
            path = V2_CHAT_PATH if protocol == "v2" else V1_CHAT_PATH
            payload = self._payload(req, protocol)
            payload["stream"] = False
            try:
                data = await self._post_json(path, payload)
            except ProviderError as exc:
                fallback = (
                    self.profile.protocol == "auto"
                    and protocol == "v2"
                    and exc.status in PROTOCOL_FALLBACK_STATUSES
                )
                if not fallback:
                    raise
                continue
            self._protocol = protocol
            events = parse_completion(protocol, data)
            if not any(isinstance(event, Usage) for event in events):
                chars = sum(len(event.text) for event in events if isinstance(event, Delta))
                events.insert(len(events) - 1, estimate_usage(chars))
            for event in events:
                yield event
            return

    def _map_http(self, error: _HttpStatus) -> ProviderError:
        hint = "error.hint.gigachat_404" if error.status == 404 else None
        return error_from_status(
            error.status,
            body=error.body,
            retry_after=error.retry_after,
            hint_key=hint,
        )

    def _backoff(self, attempt: int, error: ProviderError) -> float:
        """``Retry-After`` либо экспонента 1/2/4 с джиттером 0–250 мс (ТЗ §4.2)."""
        if error.retry_in_s is not None:
            return error.retry_in_s
        index = min(attempt, len(self._retry.backoff_s)) - 1
        base = self._retry.backoff_s[max(0, index)]
        return base + self._rng() * self._retry.jitter_ms / 1000.0

    # --- построение запроса ------------------------------------------------

    def _payload(self, req: ChatRequest, protocol: str) -> dict[str, Any]:
        return self._payload_v2(req) if protocol == "v2" else self._payload_v1(req)

    def _payload_v1(self, req: ChatRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": req.model or self.default_model,
            "messages": [_v1_message(message) for message in req.messages],
            "stream": req.stream,
        }
        if req.tools:
            payload["functions"] = [_v1_function(spec) for spec in req.tools]
        payload.update(_sampling_options(req))
        if req.response_schema:
            payload["response_format"] = _response_format(req)
        if req.stream:
            payload["update_interval"] = _interval_seconds(_interval_ms(req, self.profile))
        return payload

    def _payload_v2(self, req: ChatRequest) -> dict[str, Any]:
        options: dict[str, Any] = _sampling_options(req)
        if req.response_schema:
            options["response_format"] = _response_format(req)
        if req.tools and self._caps.parallel_tool_calls:
            options["parallel_tool_calls"] = True
        if req.stream:
            options["update_interval"] = _interval_seconds(_interval_ms(req, self.profile))
        payload: dict[str, Any] = {
            "model": req.model or self.default_model,
            "messages": [_v2_message(message) for message in req.messages],
            "stream": req.stream,
        }
        if options:
            payload["model_options"] = options
        if req.tools:
            payload["tools"] = [_v2_tools(req.tools)]
        return payload

    def _headers(self, token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token}",
            "Accept": "text/event-stream, application/json",
            "Content-Type": "application/json",
            **self._common_headers(),
        }

    def _common_headers(self) -> dict[str, str]:
        """``X-Request-ID`` на каждый запрос, ``User-Agent`` с версией (ТЗ §4.2)."""
        return {"X-Request-ID": str(uuid.uuid4()), "User-Agent": f"chernysh/{__version__}"}

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.api_base,
                timeout=self._timeouts.as_httpx(),
                verify=str(self._ca_bundle) if self._ca_bundle else True,
            )
        return self._client

    async def _get_json(self, path: str) -> dict[str, Any]:
        data = await self._get_any(path)
        return data if isinstance(data, dict) else {}

    async def _get_any(self, path: str) -> Any:
        """GET c разбором JSON любого верхнего уровня (объект или массив)."""
        client = await self._get_client()
        token = await self.access_token()
        try:
            response = await client.get(path, headers=self._headers(token))
        except httpx.HTTPError as exc:
            raise network_error(exc, policy=self._retry) from exc
        return self._checked(response)

    async def _post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        data = await self._post_any(path, payload)
        return data if isinstance(data, dict) else {}

    async def _post_any(self, path: str, payload: dict[str, Any]) -> Any:
        client = await self._get_client()
        token = await self.access_token()
        try:
            response = await client.post(path, json=payload, headers=self._headers(token))
        except httpx.HTTPError as exc:
            raise network_error(exc, policy=self._retry) from exc
        return self._checked(response)

    def _checked(self, response: httpx.Response) -> Any:
        """Разобрать тело; не-2xx превратить в :class:`ProviderError` по §4.5."""
        parsed = _load_json(response.text)
        body = parsed if isinstance(parsed, dict) else {}
        if response.status_code >= 400:
            raise self._map_http(_HttpStatus.from_response(response, body))
        return parsed

    async def aclose(self) -> None:
        """Закрыть собственный клиент; внешний остаётся у создателя."""
        if self._client is not None and self._client is not self._external_client:
            await self._client.aclose()
        self._client = self._external_client


# --- маппинг сообщений в формат протокола -----------------------------------


def _has_tool_history(payload: dict[str, Any]) -> bool:
    """Есть ли в истории инструментальный круг: вызов функции или её результат.

    Только сообщения, но не поле `tools`: 422 на запросе с инструментами — это как
    раз сигнал «v2 этих моделей инструменты не умеют», и запасной переход на v1 тут
    нужен (§4.2). А 422 внутри круга — это форма нашего результата, запасной
    протокол её не исправит (ADR-0021).
    """
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        if message.get("function_call") or message.get("tool_calls"):
            return True
        if str(message.get("role", "")) in ("function", "tool"):
            return True
        content = message.get("content")
        if isinstance(content, list) and any(
            isinstance(part, dict) and ("function_result" in part or "function_call" in part)
            for part in content
        ):
            return True
    return False


def _result_json(text: str) -> str:
    """Результат функции для сервера: только валидный JSON (§4.1, ADR-0021).

    Замер 2026-12-04: GigaChat на обоих протоколах отвергает текстовый результат —
    v2 отвечает `422 invalid function result … JSON parse error`, v1 — `400
    invalid JSON syntax`. Оборачиваем без потерь: `{"text": …}`.
    """
    return json.dumps({"text": text}, ensure_ascii=False)


def _v1_message(message: Message) -> dict[str, Any]:
    role = "function" if message.role == "tool" else message.role
    content = message.content if role != "function" else _result_json(message.content)
    payload: dict[str, Any] = {"role": role, "content": content}
    if role == "function":
        payload["name"] = message.function_name or message.name or ""
    if message.tool_calls:
        call = message.tool_calls[0]
        # `arguments` остаётся объектом: строкой сервер отвечает 400 (замер ADR-0021)
        payload["function_call"] = {"name": call.name, "arguments": call.arguments}
        if call.id:
            payload["functions_state_id"] = call.id
    return payload


def _v2_message(message: Message) -> dict[str, Any]:
    if message.role == "tool":
        # роль остаётся `tool` (замер: v2 принимает и `tool`, и `function`), а вот
        # `result` обязан быть JSON — текстом сервер отвечает 422 (ADR-0021)
        content: list[dict[str, Any]] = [
            {
                "function_result": {
                    "name": message.function_name or message.name or "",
                    "result": _result_json(message.content),
                }
            }
        ]
    else:
        content = _v2_content(message)
    payload: dict[str, Any] = {"role": message.role, "content": content}
    if message.tool_state_id:
        payload["tool_state_id"] = message.tool_state_id
    return payload


def _v2_content(message: Message) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = []
    if message.content:
        content.append({"text": message.content})
    content.extend({"files": {"id": file_id}} for file_id in message.files)
    content.extend(
        {"function_call": {"name": call.name, "arguments": call.arguments}}
        for call in message.tool_calls
    )
    return content


def _v1_function(spec: ToolSpec) -> dict[str, Any]:
    return {"name": spec.name, "description": spec.description, "parameters": spec.parameters}


def _v2_tools(specs: list[ToolSpec]) -> dict[str, Any]:
    return {
        "functions": {
            "specifications": [
                {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                }
                for spec in specs
            ]
        }
    }


def _sampling_options(req: ChatRequest) -> dict[str, Any]:
    options: dict[str, Any] = {}
    if req.temperature is not None:
        options["temperature"] = req.temperature
    if req.top_p is not None:
        options["top_p"] = req.top_p
    if req.max_tokens is not None:
        options["max_tokens"] = req.max_tokens
    return options


def _response_format(req: ChatRequest) -> dict[str, Any]:
    """``{type: json_schema, schema, strict}`` — форма из api.yml, не OpenAI (§4.3)."""
    return {"type": "json_schema", "schema": req.response_schema or {}, "strict": True}


def _interval_ms(req: ChatRequest, profile: ProviderProfile) -> int:
    """Интервал стрима: запрос важнее профиля (в ``ask`` и пайпах — 0, ТЗ §4.2)."""
    return profile.update_interval_ms if req.update_interval_ms is None else req.update_interval_ms


def _interval_seconds(ms: int) -> float:
    """``update_interval`` в api.yml измеряется **секундами** (ADR-0003)."""
    return round(max(0, ms) / 1000.0, 3)


# --- мелкие помощники разбора ------------------------------------------------


def _load_json(text: str) -> Any:
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None


def _json_body(response: httpx.Response) -> dict[str, Any]:
    parsed = _load_json(response.text)
    return parsed if isinstance(parsed, dict) else {}


async def _error_body(response: httpx.Response) -> dict[str, Any]:
    try:
        raw = await response.aread()
    except httpx.HTTPError as exc:  # сеть умерла при чтении тела ошибки
        raise network_error(exc, policy=RetryPolicy()) from exc
    parsed = _load_json(raw.decode("utf-8", errors="replace"))
    return parsed if isinstance(parsed, dict) else {}


def _plain_text(content: Any) -> str:
    """Текст из `content` любой формы v2: строка или массив `{text: …}` (§4.1)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(part.get("text"))
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    return ""


def _choices(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw = payload.get("choices")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _first_finish_reason(payload: dict[str, Any]) -> str | None:
    for choice in _choices(payload):
        reason = choice.get("finish_reason")
        if reason:
            return str(reason)
    return None


def _v2_parts(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Откуда v2 берёт текст: `choices[].delta|message` или верхний `messages[]`.

    Пример в спецификации показывает `choices[].delta`, а живой GigaChat-2
    (замер 2026-12-04, `GigaChat-2:2.0.30.01`) отдаёт `messages:[{role,content}]`
    без `choices`. Читались только `choices` — и ответ терялся молча, «Модель не
    вернула текста» (§17.11: расхождение фиксировать, а не подгонять молча).
    """
    parts: list[dict[str, Any]] = []
    for choice in _choices(payload):
        for key in ("delta", "message"):
            source = choice.get(key)
            if isinstance(source, dict):
                parts.append(source)
    for message in as_list(payload, "messages"):
        if isinstance(message, dict):
            parts.append(message)
    return parts


def _already_said(source: dict[str, Any], emitted: str) -> bool:
    """Повтор ли это: текст сообщения уже отдан в стрим (§8, без двойной озвучки)."""
    text = _plain_text(source.get("content"))
    if not text or not emitted:
        return False
    return text in emitted or emitted.startswith(text)


def _expiry_seconds(body: dict[str, Any], now: float) -> float:
    """``expires_at`` (секунды/миллисекунды), фолбэк ``expires_in``, затем 30 мин."""
    raw = body.get("expires_at")
    if isinstance(raw, (int, float)) and raw > 0:
        return normalize_expiry(raw)
    lives = body.get("expires_in")
    if isinstance(lives, (int, float)) and lives > 0:
        return now + float(lives)
    return now + TOKEN_LIFETIME_FALLBACK_S


def estimate_usage(text_chars: int) -> Usage:
    """Оценка токенов ответа, когда провайдер не отдал ``usage`` (ТЗ §4.3)."""
    size = max(0, text_chars // 4)
    return Usage(prompt=0, completion=size, total=size, estimated=True)


def parse_completion(protocol: str, data: dict[str, Any]) -> list[ProviderEvent]:
    """Разобрать не-потоковый ответ (ТЗ §4.4).

    Порядок совпадает со стримом: текст → вызовы инструментов → usage → finish,
    что проверяет контрактный тест (§14).
    """
    parser = StreamParser(protocol=protocol)
    events: list[ProviderEvent] = []
    if protocol == "v2":
        for message in data.get("messages") or []:
            if not isinstance(message, dict):
                continue
            events.extend(parser.feed_content(message.get("content")))
            call = message.get("function_call")
            if isinstance(call, dict):
                parser.feed_call(call)
    else:
        for choice in _choices(data):
            message = choice.get("message")
            if not isinstance(message, dict):
                continue
            events.extend(parser.feed_content(message.get("content")))
            call = message.get("function_call")
            if isinstance(call, dict):
                parser.feed_call(call)
    events.extend(parser.usage_events(data))
    reason = _first_finish_reason(data) or str(data.get("finish_reason") or "stop")
    events.extend(parser.finish(reason, data))
    return events


__all__ = [
    "AUTH_PATH",
    "MS_EPOCH_THRESHOLD",
    "PROTOCOL_FALLBACK_STATUSES",
    "TOKEN_REFRESH_MARGIN_S",
    "V1_CHAT_PATH",
    "V2_CHAT_PATH",
    "GigaChatProvider",
    "StreamParser",
    "TokenState",
    "estimate_usage",
    "normalize_expiry",
    "parse_completion",
]
