"""Контракт инструментов (ТЗ §7): один `ToolSpec`, политики, sandbox, результат.

Здесь нет ни одного конкретного инструмента — только форма, которую видят
цикл агента и адаптеры провайдеров:

* :class:`ToolSpec` — описание **и** политика (таймаут, лимит вывода, нужно ли
  подтверждение). §7 требует один формат на все протоколы; конвертацию в
  `tools[]` / `functions[]` делает адаптер, а не ядро (§17.4).
* :class:`ToolError` — отказ с кодом из таблицы §3, чтобы фронтенд и речь
  переводили его один раз, а не догадывались по тексту.
* :class:`ApprovalRequest` / :class:`Approver` — подтверждение. Ядро умеет
  только спросить; как именно спрашивать (строка в line-mode, кнопки в web) —
  дело фронтенда (§17.1).
* :func:`resolve_in_sandbox` — единственная дверь в файловую систему.

Пути в отказах и подсказках не содержат секретов: вывод инструментов
маскируется в рантайме (:mod:`chernysh.core.export.mask_secrets`).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import ConfigDict

from ...i18n import Translator
from ..provider import ToolSpec as WireSpec

#: Сколько секунд ждём ответ на подтверждение (§7: «Таймаут подтверждения = 120 с»)
APPROVAL_TIMEOUT_S = 120
#: варианты ответа, порядок = порядок кнопок 1/2/3 в web (Ф3, §7)
DECISIONS: tuple[Decision, ...] = ("yes", "no", "explain")
#: префиксы переменных, которые не уходят в дочерний процесс (§7, чистка окружения)
SECRET_ENV_PREFIXES = ("GIGACHAT_", "OPENAI_", "CHERNYSH_", "AZURE_", "AWS_")

KIB = 1024

#: политика подтверждения из таблицы §7
ConfirmPolicy = Literal["never", "always", "new_domain"]
#: чем отвечает пользователь на подтверждение (§7: «Да, нет или объясни»)
Decision = Literal["yes", "no", "explain"]
#: род подтверждения: от него зависят заголовок речи и кнопки (ТЗ §3)
ApprovalKind = Literal["shell", "write", "edit", "web"]
#: коды отказов; «validation» назван в §7 прямо, остальные — из таблицы §3
FailureCode = Literal[
    "validation",
    "not_found",
    "too_large",
    "binary",
    "timeout",
    "denied",
    "network",
    "internal",
]


class ToolError(Exception):
    """Инструмент отказался работать.

    Args:
        code: код из :data:`FailureCode` — уходит в `tool_result` и в историю.
        key: ключ i18n для человека; если пусто, звучит `message`.
        params: аргументы форматирования для `key`.
        message: техническая деталь (путь, лимит) — в речь не идёт сама по себе.
    """

    def __init__(
        self,
        code: FailureCode,
        *,
        key: str = "",
        params: Mapping[str, Any] | None = None,
        message: str = "",
    ) -> None:
        super().__init__(key or code)
        self.code = code
        self.key = key
        self.params: dict[str, Any] = dict(params or {})
        self.message = message

    def speak(self, tr: Translator) -> str:
        """Человеческая фраза об отказе (§8: то, что нельзя сделать, надо сказать)."""
        if self.key:
            return tr.t(self.key, **self.params)
        return self.message or tr.t("tool.err.internal")


class ToolSpec(WireSpec):
    """Описание инструмента для модели **и** политика его использования (ТЗ §7).

    Наследуется от contract-модели :class:`chernysh.core.provider.ToolSpec`,
    поэтому попадает в `ChatRequest.tools` без второго списка: имя, описание и
    JSON Schema идут модели, а поля ниже читаем только мы (sandbox, лимиты,
    подтверждения). Адаптеры их игнорируют (§17.4).

    Attributes:
        name: имя, которое видит модель.
        description: зачем инструмент и что возвращает; модель читает его,
            поэтому текст берётся из i18n — на языке пользователя (§17.5).
        parameters: JSON Schema аргументов.
        confirm: нужна ли подтвердка (§7: writes и shell — всегда).
        timeout_s: потолок выполнения; 0 — взять из конфига (`tool_timeout_s`).
        max_bytes: лимит вывода в байтах (§7: 20 КБ, 200 КБ …).
        max_lines: лимит вывода в строках (run_shell — 100); 0 — не резать.
        paths: имена аргументов, которые резолвятся внутри sandbox (§7).
    """

    model_config = ConfigDict(extra="allow")

    confirm: ConfirmPolicy = "never"
    timeout_s: int = 0
    max_bytes: int = 20 * KIB
    max_lines: int = 0
    paths: tuple[str, ...] = ()


@dataclass(slots=True)
class Clip:
    """Вывод после обрезки по лимитам §7 — с честным счётчиком отброшенного."""

    text: str
    dropped_lines: int = 0
    dropped_bytes: int = 0

    @property
    def truncated(self) -> bool:
        return self.dropped_lines > 0 or self.dropped_bytes > 0


@dataclass(slots=True)
class ToolResult:
    """Итог одного вызова: что сказать модели и что показать человеку.

    Attributes:
        ok: False — модель получает отказ и может его объяснить пользователю.
        output: текст для модели (уже обрезан и замаскирован).
        summary: одна строка для «Хода работы» и `tool_result.summary` (§3).
        elapsed_ms: сколько длился вызов (§3 требует его в событии).
        clip: чем пришлось пожертвовать из-за лимитов §7.
        code: код отказа из :data:`FailureCode`, если `ok` — False.
        detail: фраза для человека (уже переведённая).
    """

    ok: bool = True
    output: str = ""
    summary: str = ""
    elapsed_ms: int = 0
    clip: Clip = field(default_factory=lambda: Clip(text=""))
    code: str = ""
    detail: str = ""


@dataclass(slots=True, frozen=True)
class ApprovalRequest:
    """Запрос подтверждения (ТЗ §3 `approval_request`, §7 текст).

    Attributes:
        id: связывает `approval_request` с `approval_result` (§3).
        kind: род действия — от него зависит заголовок и иконка.
        title: «Изменить файл src/app.py» — коротко, без пути за sandbox.
        detail: «добавлено 3 строки, удалено 1» — то, что озвучивается сразу.
        lines: полный diff для «объясни» (§7:details звучит построчно).
    """

    id: str
    kind: ApprovalKind
    title: str
    detail: str = ""
    lines: tuple[str, ...] = ()
    #: аргументы вызова — их показывает «объясни», когда своего diff нет (§7)
    args: Mapping[str, str] = field(default_factory=dict)

    @property
    def options(self) -> tuple[str, ...]:
        """Варианты ответа — тот же порядок, что у кнопок 1/2/3 в web (§7)."""
        return ("да", "нет", "объясни")


@dataclass(slots=True, frozen=True)
class ApprovalDraft:
    """Что инструмент просит подтвердить — до того, как у запроса появится id.

    Рантайм добавляет :attr:`ApprovalRequest.id` и озвучивает `title` + `detail`
    (§8.2); `lines` нужны только для «объясни» (§7: полный diff построчно).

    Attributes:
        remember: ключ запоминания (§7: `web_fetch` спрашивает «при первом
            домене») — пусто значит спрашивать каждый раз.
    """

    kind: ApprovalKind
    title: str
    detail: str = ""
    lines: tuple[str, ...] = ()
    remember: str = ""
    #: аргументы вызова — «объясни» печатает их, если своего diff нет (§7)
    args: Mapping[str, Any] = field(default_factory=dict)


@runtime_checkable
class Approver(Protocol):
    """Способность фронтенда спросить разрешение (§17.1: ядро не печатает)."""

    def __call__(self, request: ApprovalRequest) -> Decision:
        """Вернуть решение; блокирующий вызов — вне потока событий."""
        ...


@dataclass(slots=True)
class ToolContext:
    """Всё, что нужно инструменту для честной работы в этом диалоге.

    Attributes:
        sandbox: корень, за который файл-операции не выходят (§7).
        tr: переводчик — тексты отказов и сводок живут в i18n (§17.5).
        env: окружение дочерних процессов; строится :func:`clean_env` (§7).
        clock: часы для замера длительности (в тестах — подменные).
    """

    sandbox: Path
    tr: Translator
    #: текущий диалог — нужен событиям §3, у инструментов пути от него не зависят
    session_id: str = ""
    env: Mapping[str, str] = field(default_factory=dict)
    clock: Callable[[], float] = field(default=lambda: 0.0)
    #: потолок одного вызова в секундах; 0 — брать из :attr:`ToolSpec.timeout_s`
    timeout_s: int = 0

    def elapsed_ms(self, started: float) -> int:
        """Миллисекунды от `started` до сейчас (§3 `tool_result.elapsed_ms`)."""
        return max(0, int((self.clock() - started) * 1000))


Handler = Callable[[dict[str, Any], ToolContext], str | ToolResult]
#: черновик подтверждения: считается по аргументам, до всякой записи на диск
Draft = Callable[[dict[str, Any], ToolContext], ApprovalDraft]


@dataclass(slots=True)
class Tool:
    """Инструмент: спецификация §7 плюс реализация и черновик подтверждения."""

    spec: ToolSpec
    handler: Handler
    preview: Draft | None = None

    @property
    def name(self) -> str:
        return self.spec.name

    def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """Вызвать реализацию, привести вывод к :class:`ToolResult`.

        Отказ (:class:`ToolError`) не проглатывается — рантайм превращает его в
        `tool_result{ok:false}` и в озвученную фразу (§7).
        """
        started = ctx.clock()
        raw = self.handler(args, ctx)
        result = raw if isinstance(raw, ToolResult) else ToolResult(output=raw)
        if not result.elapsed_ms:
            result.elapsed_ms = ctx.elapsed_ms(started)
        return result


def resolve_in_sandbox(
    raw: str | Path,
    sandbox: Path,
    *,
    must_exist: bool = False,
    key_hint: str = "",
) -> Path:
    """Разрешить путь строго внутри `sandbox` (ТЗ §7, «безопасность»).

    Проверка идёт **после** ``realpath``: симлинк на `/etc` остаётся ссылкой на
    `/etc`, а не обманкой, и `..` в середине пути тоже разворачивается заранее.
    Относительные пути считаются от sandbox — модель не обязана знать, где живёт
    проект.

    Args:
        raw: путь из аргумента инструмента (может быть относительным).
        sandbox: корень из конфига (`agent.sandbox_root`, §5).
        must_exist: для чтения — файла обязано не быть? нет: оно должно быть.
        key_hint: ключ i18n для сообщения об отказе.

    Returns:
        Нормализованный абсолютный путь внутри sandbox.

    Raises:
        ToolError: ``validation`` — выход за sandbox; ``not_found`` — файла нет.
    """
    base = Path(sandbox).expanduser().resolve()
    given = Path(raw).expanduser()
    if not given.is_absolute():
        given = base / given
    # `strict=False` намеренно: несуществующий файл (запись!) тоже надо проверить
    real = given.resolve()
    if real != base and base not in real.parents:
        raise ToolError(
            "validation", key="tool.err.outside", params={"path": display_path(real, base)}
        )
    if must_exist and not real.exists():
        raise ToolError(
            "not_found", key="tool.err.not_found", params={"path": display_path(real, base)}
        )
    return real


def display_path(path: Path, sandbox: Path) -> str:
    """Путь для показа и речи: относительно sandbox, через «/» (§8, п. 5).

    Обратный слэш скринридер читает как «бэкслеш» и путает разметку, поэтому
    Windows-пути становятся unix-подобными — тот же приём, что в `speakable`.
    """
    base = Path(sandbox).expanduser().resolve()
    real = path.resolve()
    try:
        rel = real.relative_to(base)
    except ValueError:
        rel = real
    return rel.as_posix()


def clean_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Окружение для дочернего процесса без токенов (ТЗ §7, «чистка окружения»).

    Берём только то, без чего команда не запустится (системные переменные
    Windows, `PATH`, `HOME`), и выкидываем префиксы провайдеров: `run_shell` не
    должен уметь читать ключи из собственного окружения.
    """
    source = os.environ if env is None else env
    kept: dict[str, str] = {}
    for name, value in source.items():
        upper = name.upper()
        if upper.startswith(SECRET_ENV_PREFIXES):
            continue
        if (
            upper
            in {
                "PATH",
                "HOME",
                "USERPROFILE",
                "SYSTEMROOT",
                "WINDIR",
                "TEMP",
                "TMP",
                "LANG",
                "LC_ALL",
            }
            or upper.startswith(("PYTHON", "NODE"))
            or upper in {"SHELL", "PWD", "TMPDIR"}
        ):
            kept[name] = value
    return kept


def clip_output(text: str, *, max_bytes: int = 0, max_lines: int = 0) -> Clip:
    """Обрезать вывод по лимитам §7, посчитав, сколько отброшено.

    Строки режутся первыми: «вывод обрезан, N строк» (§7 для `run_shell`)
    говорит именно о строках, а байтовый лимит — страховка для файлов.
    """
    lines = text.splitlines()
    dropped_lines = 0
    if max_lines and len(lines) > max_lines:
        dropped_lines = len(lines) - max_lines
        lines = lines[:max_lines]
    body = "\n".join(lines)
    dropped_bytes = 0
    if max_bytes and len(body.encode("utf-8", "replace")) > max_bytes:
        keep = body.encode("utf-8", "replace")[:max_bytes]
        body = keep.decode("utf-8", "ignore")
        dropped_bytes = len(text.encode("utf-8", "replace")) - len(keep)
    return Clip(text=body, dropped_lines=dropped_lines, dropped_bytes=dropped_bytes)


def arg_str(args: Mapping[str, Any], name: str, *, default: str = "") -> str:
    """Строковый аргумент с терпимостью к ``null`` и числам.

    Модель шлёт JSON: `path: null` или `depth: "2"` — частые случаи, и падать
    на них дороже, чем аккуратно привести к строке.
    """
    value = args.get(name, default)
    if value is None:
        return default
    return value if isinstance(value, str) else str(value)


def arg_int(args: Mapping[str, Any], name: str, *, default: int, maximum: int | None = None) -> int:
    """Целый аргумент; нечисловое и отрицательное — молча становится `default`.

    `maximum` — потолок из §7 (например 200 строк у `read_file`): модель может
    попросить больше, и это не ошибка, а просто потолок.
    """
    raw = args.get(name, default)
    try:
        value = int(raw if isinstance(raw, (int, float)) else str(raw).strip())
    except (TypeError, ValueError):
        value = default
    if value < 0:
        value = default
    return min(value, maximum) if maximum is not None else value


def looks_binary(head: bytes) -> bool:
    """Бинарный ли файл (ТЗ §7: `read_file` отказывает на бинарных).

    Признаки — NUL в начале и нечитаемая доля управляющих байтов: кодировку мы
    угадываем, а пользователю надо сказать «это не текст», а не сыпать кракозябрами.
    """
    if b"\x00" in head:
        return True
    if not head:
        return False
    weird = sum(1 for b in head if b < 9 or (13 < b < 32) or b == 127)
    return weird / len(head) > 0.3


def iter_tools(tools: Sequence[Tool]) -> Iterator[str]:
    """Имена инструментов — для логов и сверки с `supports` конфига."""
    yield from (tool.name for tool in tools)


__all__ = [
    "APPROVAL_TIMEOUT_S",
    "DECISIONS",
    "KIB",
    "SECRET_ENV_PREFIXES",
    "ApprovalDraft",
    "ApprovalKind",
    "ApprovalRequest",
    "Approver",
    "Clip",
    "ConfirmPolicy",
    "Decision",
    "Draft",
    "FailureCode",
    "Handler",
    "Tool",
    "ToolContext",
    "ToolError",
    "ToolResult",
    "ToolSpec",
    "arg_int",
    "arg_str",
    "clean_env",
    "clip_output",
    "display_path",
    "iter_tools",
    "looks_binary",
    "resolve_in_sandbox",
]
