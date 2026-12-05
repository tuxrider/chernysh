"""Общие модели провайдеров и маппинг ошибок (ТЗ §4, §4.5).

Модуль не знает ни о каком конкретном протоколе: здесь живёт ``Protocol``
``LLMProvider``, общие модели и таблицы, которыми пользуются адаптеры. Ядро не
содержит ветвлений по имени провайдера (ТЗ §17.12) — всё различие в адаптерах и
в ``Capabilities``.
"""

from __future__ import annotations

import re
import ssl
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

Role = Literal["system", "user", "assistant", "tool"]
ErrorCode = Literal[
    "auth",
    "rate_limit",
    "network",
    "cert",
    "validation",
    "server",
    "internal",
]
FinishReason = Literal["stop", "length", "tool_calls", "content_filter", "cancelled", "error"]
CapabilityName = Literal[
    "stream",
    "tools",
    "parallel_tool_calls",
    "json_schema",
    "reasoning",
    "images",
    "files",
    "token_count",
]


class Message(BaseModel):
    """Одно сообщение истории в протоколонезависимом виде (ТЗ §6.1)."""

    model_config = ConfigDict(extra="allow")

    role: Role
    content: str = ""
    name: str | None = None
    # OpenAI-совместимые
    tool_call_id: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    # GigaChat v2: результат функции описывается именем, без call_id
    function_name: str | None = None
    tool_state_id: str | None = None
    #: id файлов, загруженных в хранилище провайдера (GigaChat ``content[].files``,
    #: OpenAI ``image_url`` с data-URI) — ТЗ §4.1, §4.3
    files: list[str] = Field(default_factory=list)


class ToolCall(BaseModel):
    """Вызов инструмента, собранный из фрагментов стрима (ТЗ §4.3)."""

    model_config = ConfigDict(extra="allow")

    id: str = ""
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    raw_arguments: str = ""


class ToolSpec(BaseModel):
    """Описание инструмента; конвертация в формат протокола — в адаптере (ТЗ §7)."""

    model_config = ConfigDict(extra="allow")

    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)


class Capabilities(BaseModel):
    """Возможности профиля+модели (ТЗ §4.4)."""

    model_config = ConfigDict(extra="allow")

    stream: bool = False
    tools: bool = False
    parallel_tool_calls: bool = False
    json_schema: bool = False
    reasoning: bool = False
    images: bool = False
    files: bool = False
    token_count: bool = False
    #: как получены: проба / явный список в конфиге / дефолты адаптера
    source: Literal["probe", "config", "default"] = "default"
    probed_at: str | None = None
    notes: list[str] = Field(default_factory=list)

    def degraded_notes(self) -> list[str]:
        """Ключи i18n для озвученной деградации (ТЗ §4.4)."""
        notes: list[str] = []
        if not self.tools:
            notes.append("cap.degraded.tools")
        if not self.stream:
            notes.append("cap.degraded.stream")
        if not self.json_schema:
            notes.append("cap.degraded.json_schema")
        if not self.token_count:
            notes.append("cap.degraded.token_count")
        return notes


class ChatRequest(BaseModel):
    """Запрос к провайдеру. ``probe=True`` — служебная проба (ТЗ §4.4)."""

    model_config = ConfigDict(extra="allow")

    model: str
    messages: list[Message]
    tools: list[ToolSpec] = Field(default_factory=list)
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    stream: bool = True
    response_schema: dict[str, Any] | None = None
    response_schema_name: str = "answer"
    #: проба возможностей: короткие ответы, без side effects
    probe: bool = False
    #: переопределить интервал стрима профиля (в ``ask`` и пайпах — 0, ТЗ §4.2)
    update_interval_ms: int | None = None


# --- события провайдера ------------------------------------------------------


class Delta(BaseModel):
    type: Literal["delta"] = "delta"
    text: str = ""


class Reasoning(BaseModel):
    type: Literal["reasoning"] = "reasoning"
    text: str = ""
    source: Literal["provider"] = "provider"


class ToolCallEvent(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    call: ToolCall


class Usage(BaseModel):
    type: Literal["usage"] = "usage"
    prompt: int = 0
    completion: int = 0
    total: int = 0
    estimated: bool = False


class Finish(BaseModel):
    type: Literal["finish"] = "finish"
    reason: FinishReason = "stop"
    #: сырой finish_reason провайдера — для логов и ADR (ТЗ §17.11)
    raw: str | None = None


ProviderEvent = Annotated[
    Delta | Reasoning | ToolCallEvent | Usage | Finish, Field(discriminator="type")
]


@runtime_checkable
class LLMProvider(Protocol):
    """Контракт провайдера (ТЗ §4)."""

    kind: str
    name: str

    async def capabilities(self) -> Capabilities: ...

    async def models(self) -> list[str]: ...

    def chat(self, req: ChatRequest) -> AsyncIterator[ProviderEvent]: ...

    async def count_tokens(self, messages: list[Message]) -> int | None: ...

    async def aclose(self) -> None: ...


# --- ошибки -----------------------------------------------------------------


@dataclass(slots=True)
class ErrorRule:
    code: ErrorCode
    i18n_key: str
    retry: bool = False
    #: максимум повторов по этому коду (ТЗ §4.2, §4.5)
    attempts: int = 0


#: §4.5: HTTP-код → (код события, ключ озвучки, ретраи)
ERROR_RULES: dict[int, ErrorRule] = {
    401: ErrorRule("auth", "error.auth.spoken"),
    402: ErrorRule("auth", "error.quota.spoken"),
    403: ErrorRule("auth", "error.forbidden.spoken"),
    404: ErrorRule("validation", "error.model_unavailable.spoken"),
    413: ErrorRule("validation", "error.too_big.spoken"),
    422: ErrorRule("validation", "error.too_big.spoken"),
    429: ErrorRule("rate_limit", "error.rate_limit.spoken", retry=True, attempts=3),
    500: ErrorRule("server", "error.server.spoken", retry=True, attempts=2),
    502: ErrorRule("server", "error.server.spoken", retry=True, attempts=2),
    503: ErrorRule("server", "error.server.spoken", retry=True, attempts=2),
    504: ErrorRule("server", "error.server.spoken", retry=True, attempts=2),
}

#: OpenAI-совместимые серверы отдают ``insufficient_quota`` в ``error.code``.
QUOTA_CODES = frozenset({"insufficient_quota", "quota_exceeded", "insufficient_balance"})


class ProviderError(Exception):
    """Ошибка провайдера с готовым ``spoken``-вариантом (ТЗ §17.6).

    Attributes:
        code: код события ``error`` из ТЗ §3.
        i18n_key: ключ базовой озвученной фразы (§4.5).
        status: HTTP-код, если он был.
        detail: технический текст из ответа провайдера — только в лог.
        retry_in_s: сколько ждать по ``Retry-After``.
        hint_key: не более одного уточнения от адаптера (§4.5).
        retry_attempts: сколько повторов разрешено адаптеру (0 — не повторять).
    """

    def __init__(
        self,
        code: ErrorCode,
        *,
        i18n_key: str,
        status: int | None = None,
        detail: str = "",
        retry_in_s: float | None = None,
        hint_key: str | None = None,
        retry_attempts: int = 0,
        params: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(f"{code}: {detail or i18n_key}")
        self.code = code
        self.i18n_key = i18n_key
        self.status = status
        self.detail = detail
        self.retry_in_s = retry_in_s
        self.hint_key = hint_key
        self.retry_attempts = retry_attempts
        self.params: dict[str, Any] = params or {}

    @property
    def retryable(self) -> bool:
        return self.retry_attempts > 0

    def __copy__(self) -> ProviderError:
        """Копия без `deepcopy`: у ошибки обязательный keyword-аргумент (§17.3).

        Стандартный `copy.deepcopy` восстанавливает исключение позиционными
        аргументами и падает с `TypeError: missing i18n_key` — то есть сама ошибка
        производила новую ошибку. Здесь этого достаточно: поля неизменяемые, а
        `params` копируется отдельно.
        """
        return ProviderError(
            self.code,
            i18n_key=self.i18n_key,
            status=self.status,
            detail=self.detail,
            retry_in_s=self.retry_in_s,
            hint_key=self.hint_key,
            retry_attempts=self.retry_attempts,
            params=dict(self.params),
        )

    def __deepcopy__(self, memo: dict[int, Any]) -> ProviderError:
        clone = self.__copy__()
        memo[id(self)] = clone
        return clone


@dataclass(slots=True)
class RetryPolicy:
    """Политика повторов адаптера (ТЗ §4.2, §4.3)."""

    rate_limit: int = 3
    server: int = 2
    network: int = 2
    backoff_s: tuple[float, ...] = (1.0, 2.0, 4.0)
    jitter_ms: int = 250


@dataclass(slots=True)
class TimeoutPolicy:
    connect_s: float = 10.0
    read_s: float = 120.0
    total_s: float = 300.0
    #: таймаут «тишины» в стриме (ТЗ §18)
    idle_s: float = 30.0

    def as_httpx(self) -> Any:  # httpx.Timeout
        import httpx

        return httpx.Timeout(
            connect=self.connect_s, read=self.read_s, write=self.read_s, pool=self.connect_s
        )


def rule_for_status(status: int, body: dict[str, Any] | None = None) -> ErrorRule:
    """§4.5, включая ``insufficient_quota`` и диапазоны 4xx/5xx."""
    code_field = ""
    if body:
        err = body.get("error")
        if isinstance(err, dict):
            code_field = str(err.get("code") or err.get("type") or "")
        code_field = code_field or str(body.get("code") or "")
    if code_field.lower() in QUOTA_CODES:
        return ERROR_RULES[402]
    if status in ERROR_RULES:
        return ERROR_RULES[status]
    if status == 400:
        return ErrorRule("validation", "error.too_big.spoken")
    if 500 <= status < 600:
        return ErrorRule("server", "error.server.spoken", retry=True, attempts=2)
    if 400 <= status < 500:
        return ErrorRule("validation", "error.too_big.spoken")
    return ErrorRule("server", "error.server.spoken", retry=True, attempts=2)


def parse_retry_after(value: str | None) -> float | None:
    """`Retry-After` в секундах; HTTP-date и мусор → ``None``."""
    if not value:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def error_from_status(
    status: int,
    *,
    body: dict[str, Any] | None = None,
    retry_after: str | None = None,
    hint_key: str | None = None,
    server_attempts: int | None = None,
) -> ProviderError:
    """Собрать :class:`ProviderError` по таблице §4.5.

    Args:
        status: HTTP-код ответа.
        body: разобранный JSON тела (оба формата, см. :func:`extract_error_message`).
        retry_after: заголовок ``Retry-After``.
        hint_key: ключ i18n с уточнением адаптера (не более одного).
        server_attempts: переопределить число повторов для ``server`` — у
            OpenAI-совместимых их один (ТЗ §4.3) вместо двух (§4.2).

    Returns:
        Ошибку с полем ``retry_attempts`` для цикла повторов адаптера.
    """
    rule = rule_for_status(status, body)
    attempts = rule.attempts
    if rule.code == "server" and server_attempts is not None:
        attempts = server_attempts
    return ProviderError(
        rule.code,
        i18n_key=rule.i18n_key,
        status=status,
        detail=extract_error_message(body),
        retry_in_s=parse_retry_after(retry_after),
        hint_key=hint_key,
        retry_attempts=attempts,
    )


def network_error(exc: BaseException | str, *, policy: RetryPolicy | None = None) -> ProviderError:
    """Сетевая ошибка/таймаут — код ``network`` с двумя попытками (§4.5).

    Проверку сертификата отдаёт отдельно: «нет связи» и «цепочка не пройденa»
    лечатся разными действиями, а повтор только тратит время пользователя
    (ADR-0019).
    """
    reason = type(exc).__name__ if not isinstance(exc, str) else exc
    if not isinstance(exc, str) and cert_problem(exc):
        return cert_error(reason)
    attempts = policy.network if policy else 2
    return ProviderError(
        "network",
        i18n_key="error.network.spoken",
        detail=reason,
        retry_attempts=attempts,
    )


#: признаки проверки сертификата в тексте исключения (иногда их нет в типе)
CERT_MARKS = (
    "CERTIFICATE_VERIFY_FAILED",
    "certificate verify failed",
    "self-signed",
    "unable to get local issuer",
    "hostname mismatch",
)


def cert_problem(exc: BaseException | None) -> bool:
    """Упало ли соединение на проверке сертификата, а не на связи (§4.5, ADR-0019).

     httpx оборачивает `ssl.SSLCertVerificationError` в свой `ConnectError`, поэтому
    смотрим всю цепочку `__cause__`/`__context__`, а не только тип верхнего уровня.
    """
    seen: set[int] = set()
    node: BaseException | None = exc
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        if isinstance(node, ssl.SSLCertVerificationError):
            return True
        text = str(node)
        if any(mark in text for mark in CERT_MARKS):
            return True
        node = node.__cause__ or node.__context__
    return False


def cert_error(reason: str) -> ProviderError:
    """Сертификат не пройден: повторов нет, фраза называет причину и следующее действие."""
    return ProviderError(
        "cert",
        i18n_key="error.cert.spoken",
        detail=reason,
        retry_attempts=0,
    )


def as_list(data: dict[str, Any], key: str) -> list[Any]:
    """Поле ответа как список: вместо ``None``/скаляра — пустой список.

    Ответы реальных серверов ломают спеку (§18), поэтому разбор всегда идёт
    через этот хелпер, а не через ``data.get(key) or []``.
    """
    value = data.get(key)
    return value if isinstance(value, list) else []


def extract_error_message(body: dict[str, Any] | None) -> str:
    """Достать текст ошибки из обоих форматов: GigaChat ``{status,message}`` и
    OpenAI ``{error:{message,type,code}}`` (ТЗ §4.3)."""
    if not body:
        return ""
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or err.get("type") or "")
    if isinstance(err, str):
        return err
    return str(body.get("message") or body.get("detail") or "")


#: §4.3: finish_reason OpenAI и GigaChat → нормализованный (ТЗ §3, §6.1)
FINISH_MAP: dict[str, FinishReason] = {
    "stop": "stop",
    "end_turn": "stop",
    "length": "length",
    "max_tokens": "length",
    "tool_calls": "tool_calls",
    "function_call": "tool_calls",
    "content_filter": "content_filter",
    "blacklist": "content_filter",
    "request_blacklist": "content_filter",
    "request_whitelist": "content_filter",
    "request_filter": "content_filter",
    "response_blacklist": "content_filter",
    "cancelled": "cancelled",
    "abort": "cancelled",
    "error": "error",
    "function_call_error": "error",
}


def normalize_finish(raw: str | None) -> tuple[FinishReason, str | None]:
    """Неизвестное значение сохраняет исходник в ``raw`` и считается ``stop``:
    серверы ломают спеку, падать нельзя (ТЗ §18)."""
    if not raw:
        return "stop", raw
    return FINISH_MAP.get(raw.lower(), "stop"), raw


def estimate_tokens(text: str) -> int:
    """Грубая оценка ``len(text) // 4`` (ТЗ §4.3, §4.4)."""
    return max(0, len(text) // 4)


_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b(authorization\s*[:=]\s*)?(bearer|basic)\s+[^\s,;\"']{6,}"),
    re.compile(r"(?i)\b[0-9a-f]{32,}\b"),
    re.compile(r"\b[A-Za-z0-9+/]{36,}={0,2}\b"),
    re.compile(r"(?i)\b(sk|ghp|xox[bap])[-_][A-Za-z0-9_-]{8,}\b"),
)


def mask_secrets(text: str, *, marker: str = "[masked]") -> str:
    """§7: секреты маскируются в выводе инструментов и в логах (§1.2.5).

    Args:
        text: исходный текст (вывод команды, тело ошибки, фрагмент файла).
        marker: чем заменить секрет; локализованную строку даёт вызывающий.
    """
    out = text
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub(marker, out)
    return out


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


__all__ = [
    "FINISH_MAP",
    "Capabilities",
    "ChatRequest",
    "Delta",
    "ErrorCode",
    "ErrorRule",
    "Finish",
    "FinishReason",
    "LLMProvider",
    "Message",
    "ProviderError",
    "ProviderEvent",
    "Reasoning",
    "RetryPolicy",
    "Role",
    "TimeoutPolicy",
    "ToolCall",
    "ToolCallEvent",
    "ToolSpec",
    "Usage",
    "as_list",
    "error_from_status",
    "estimate_tokens",
    "extract_error_message",
    "mask_secrets",
    "network_error",
    "normalize_finish",
    "parse_retry_after",
    "utc_now",
]
