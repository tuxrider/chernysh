"""Исполнение инструментов: лимиты, подтверждения, события (ТЗ §6.1, §7).

Рантайм — единственное место, где вызов инструмента превращается в сообщения
истории и в события шины. Он не знает, кто спрашивает пользователя: `approver`
— это функция фронтенда, а речь делает `EventSpeaker`, слушая §3-события (§17.1).

Порядок одного шага (§6.1.3–§6.1.4):

1. `tool_call` — «модель попросила», ещё до разрешения;
2. подтверждение, если политика §7 требует (для `run_shell` — всегда);
3. исполнение в рабочем потоке (диск и процессы вешают цикл, §17 правило 4);
4. маскировка секретов в выводе (§7) и обрезка по лимитам;
5. `tool_result` + сообщение роли `tool` в историю — иначе следующий запрос
   модели не поймёт, чем закончился шаг.

Отказ пользователя — тоже исход: он пишется в историю и в `approval_result`,
чтобы экспорт (§6.3) показывал, что именно было отвергнуто.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from ...i18n import Translator
from ..events import EventBus, EventType
from ..provider import Message, ToolCall
from .base import (
    APPROVAL_TIMEOUT_S,
    ApprovalDraft,
    ApprovalKind,
    ApprovalRequest,
    Approver,
    Decision,
    Tool,
    ToolContext,
    ToolError,
    ToolResult,
    ToolSpec,
)
from .shell import RUN_SHELL

#: префикс id подтверждения — в истории видно, что это именно approval (§3)
APPROVAL_PREFIX = "ap"


@dataclass(slots=True)
class Outcome:
    """Что рантайм сделал с одним вызовом — для цикла и для тестов.

    Attributes:
        call: исходный вызов модели.
        result: итог исполнения (ok=False при отказе или ошибке).
        decision: решение пользователя, если подтверждение спрашивали.
        message: роль `tool` для следующего запроса (§6.1).
    """

    call: ToolCall
    result: ToolResult
    decision: Decision | None = None
    message: Message | None = None


class ToolRuntime:
    """Реестр инструментов + политика исполнения (ТЗ §7).

    Args:
        tools: инструменты; порядок задаёт порядок в запросе модели.
        ctx: sandbox, переводчик, окружение, часы (§5, §7).
        bus: шина событий; ``None`` — события не пишутся (для `ask`-пайпов).
        tr: переводчик фраз подтверждения; по умолчанию — из `ctx`.
        approver: как спрашивать (§7); ``None`` — подтверждение невозможно, и
            опасные действия отклоняются сами.
        approve_mode: `agent.approve` из конфига (§5); «never» не отменяет
            подтверждение `run_shell` — этого требует DoD Ф2 (§16).
        approval_timeout_s: сколько ждать ответа (§7 — 120 с).
        domains: уже подтверждённые домены для `web_fetch` (§7).
    """

    def __init__(
        self,
        tools: Sequence[Tool],
        ctx: ToolContext,
        *,
        bus: EventBus | None = None,
        tr: Translator | None = None,
        approver: Approver | None = None,
        approve_mode: str = "always",
        approval_timeout_s: int = APPROVAL_TIMEOUT_S,
        domains: set[str] | None = None,
        allowed: Iterable[str] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ctx = ctx
        self.tr = tr or ctx.tr
        self.bus = bus
        self.approver = approver
        self.approve_mode = approve_mode
        self.approval_timeout_s = approval_timeout_s
        self.domains: set[str] = domains or set()
        #: инструменты, которым пользователь доверился на весь диалог (`/allow`, §7)
        self.allowed: set[str] = set(allowed or ())
        self._clock = clock
        self._by_name = {tool.name: tool for tool in tools}
        self._tools: tuple[Tool, ...] = tuple(tools)
        self._seq = 0

    # --- реестр --------------------------------------------------------------

    def specs(self) -> list[ToolSpec]:
        """Спецификации для запроса модели (адаптер конвертирует их сам, §7)."""
        return [tool.spec for tool in self._tools]

    @property
    def tools(self) -> tuple[Tool, ...]:
        """Инструменты в порядке запроса — тот же список, что видит модель."""
        return self._tools

    def names(self) -> list[str]:
        return [tool.name for tool in self._tools]

    def get(self, name: str) -> Tool | None:
        return self._by_name.get(name)

    def allow(self, name: str) -> bool:
        """Разрешить инструмент на весь диалог (`/allow`, §7).

        Args:
            name: имя из реестра.

        Returns:
            ``False``, если имени нет в реестре или инструмент подтверждается
            всегда: `run_shell` не выключается ничем (§16, пункт приёмки Ф2).
        """
        tool = self._by_name.get(name)
        if tool is None or name == RUN_SHELL:
            return False
        self.allowed.add(name)
        return True

    def deny(self, name: str) -> bool:
        """Отозвать `/allow` — снова спрашивать каждый вызов (§7)."""
        known = name in self._by_name
        self.allowed.discard(name)
        return known

    # --- исполнение ----------------------------------------------------------

    async def execute(self, calls: Sequence[ToolCall], *, step: int = 1) -> list[Outcome]:
        """Выполнить батч вызовов §6.1; вернуть исходы по порядку.

        Args:
            calls: что запросила модель (обычно 1, редко несколько — §4.4).
            step: номер цикла для `tool_call.step` (§3).

        Returns:
            :class:`Outcome` на каждый вызов; `message` готов вставлять в
            следующий запрос.
        """
        return [await self._one(call, step) for call in calls]

    async def _one(self, call: ToolCall, step: int) -> Outcome:
        args = dict(call.arguments or {})
        await self._emit(
            "tool_call",
            {"step": step, "name": call.name, "args": args, "call_id": call.id},
        )
        tool = self._by_name.get(call.name)
        if tool is None:
            return await self._fail(
                call,
                ToolError("validation", key="tool.err.unknown", params={"name": call.name}),
            )
        started = self._clock()
        try:
            decision = await self._confirm(tool, args)
            if decision == "no":
                return await self._refused(call, tool, decision)
            result = await self._perform(tool, args)
        except ToolError as err:
            return await self._fail(call, err)
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001 — инструмент не роняет цикл (§17)
            return await self._fail(call, ToolError("internal", message=str(err)))
        result.elapsed_ms = result.elapsed_ms or max(0, int((self._clock() - started) * 1000))
        await self._emit(
            "tool_result",
            {
                "call_id": call.id,
                "ok": result.ok,
                "summary": result.summary,
                "elapsed_ms": result.elapsed_ms,
                "code": result.code,
            },
        )
        return Outcome(
            call=call,
            result=result,
            decision="yes",
            message=self._message(call, tool.name, result.output or result.detail),
        )

    async def _perform(self, tool: Tool, args: dict[str, Any]) -> ToolResult:
        """Вызов в потоке с wall-таймаутом; вывод маскируется (§7)."""
        limit = tool.spec.timeout_s or self.ctx.timeout_s or APPROVAL_TIMEOUT_S
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(tool.run, args, self.ctx), timeout=limit + 5
            )
        except TimeoutError as err:
            raise ToolError("timeout", key="tool.err.timeout", params={"seconds": limit}) from err
        result.output = _mask(result.output)
        result.summary = _mask(result.summary)
        return result

    def _message(self, call: ToolCall, tool_name: str, content: str) -> Message:
        return Message(
            role="tool",
            content=content or self.tr.t("tool.err.empty"),
            tool_call_id=call.id or None,
            name=tool_name,
        )

    # --- подтверждения -------------------------------------------------------

    def needs_approval(self, tool: Tool, args: dict[str, Any]) -> bool:
        """Спрашивать ли (ТЗ §7 таблица политик + §5 `agent.approve`).

        `run_shell` подтверждается всегда: §16 делает это пунктом приёмки Ф2,
        и `approve = "never"` не может означать «разрешить произвольные команды».
        """
        if tool.spec.confirm == "never":
            return False
        if tool.name == RUN_SHELL:
            return True
        if tool.name in self.allowed:
            return False
        if self.approve_mode == "never":
            return False
        if tool.spec.confirm == "new_domain":
            return _domain_of(args) not in self.domains
        return True

    async def _confirm(self, tool: Tool, args: dict[str, Any]) -> Decision:
        """Спросить пользователя; «объясни» повторяет вопрос с деталями (§7).

        Returns:
            ``yes``|``no``|``timeout`` — «объясни» не конечный ответ, он только
            добавляетdiff, и вопрос задаётся снова.
        """
        if not self.needs_approval(tool, args):
            return "yes"
        draft = tool.preview(args, self.ctx) if tool.preview else _plain_draft(tool, args)
        for attempt in range(_EXPLAIN_ROUNDS):
            request = self._request(draft, args, explain=attempt > 0)
            decision = await self._ask(request)
            await self._emit("approval_result", {"id": request.id, "decision": decision})
            if decision == "yes" and draft.remember:
                # §7: `web_fetch` спрашивает «при первом домене» — ответ запоминается
                self.domains.add(draft.remember)
            if decision != "explain":
                return decision
            draft = _explain_draft(tool, args, self.ctx, draft)
        return "no"

    async def _ask(self, request: ApprovalRequest) -> Decision:
        """Один вопрос с таймаутом 120 с (§7); нет спрашивающего — нет действия."""
        await self._emit(
            "approval_request",
            {
                "id": request.id,
                "kind": request.kind,
                "title": request.title,
                "detail": request.detail,
                "options": list(request.options),
            },
        )
        if self.approver is None:
            return "no"
        try:
            answer = await asyncio.wait_for(
                asyncio.to_thread(self.approver, request), timeout=self.approval_timeout_s
            )
        except TimeoutError:
            await self._timeout()
            return "no"
        return _normalize(answer)

    async def _timeout(self) -> None:
        """Озвученный отказ по таймауту (§7: «Подтверждение не получено…»).

        Строка живёт в i18n, событие — то же `approval_result`: §3 не знает
        про таймаут, а пользователю важно услышать разницу (§8.2).
        """
        await self._emit(
            "approval_result",
            {
                "id": "",
                "decision": "no",
                "reason": "timeout",
                "spoken": self.tr.t("tool.approve.timeout"),
            },
        )

    def _request(
        self, draft: ApprovalDraft, args: dict[str, Any], *, explain: bool
    ) -> ApprovalRequest:
        self._seq += 1
        title = draft.title
        if explain:
            title = self.tr.t("tool.approve.explain", title=draft.title)
        return ApprovalRequest(
            id=f"{APPROVAL_PREFIX}{self._seq}",
            kind=draft.kind,
            title=title,
            detail=draft.detail,
            lines=draft.lines,
            args=draft.args or {k: str(v)[:120] for k, v in sorted(args.items())},
        )

    # --- исходы --------------------------------------------------------------

    async def _refused(self, call: ToolCall, tool: Tool, decision: Decision) -> Outcome:
        summary = self.tr.t("tool.denied.summary", name=tool.name)
        await self._emit(
            "tool_result",
            {
                "call_id": call.id,
                "ok": False,
                "summary": summary,
                "elapsed_ms": 0,
                "code": "denied",
            },
        )
        return Outcome(
            call=call,
            result=ToolResult(ok=False, summary=summary, code="denied", detail=summary),
            decision=decision,
            message=self._message(call, tool.name, self.tr.t("tool.denied.model", name=tool.name)),
        )

    async def _fail(self, call: ToolCall, err: ToolError) -> Outcome:
        detail = err.speak(self.tr)
        await self._emit(
            "tool_result",
            {"call_id": call.id, "ok": False, "summary": detail, "elapsed_ms": 0, "code": err.code},
        )
        return Outcome(
            call=call,
            result=ToolResult(ok=False, detail=detail, summary=detail, code=err.code),
            message=self._message(call, call.name, f"error[{err.code}]: {detail}"),
        )

    async def _emit(self, type_: EventType, payload: dict[str, Any]) -> None:
        if self.bus is None:
            return
        await self.bus.emit(type_, self.ctx.session_id, **payload)


#: род подтверждения по политике инструмента (§7: заголовок зависит от него)
_KINDS: dict[str, ApprovalKind] = {
    "never": "write",
    "always": "write",
    "new_domain": "web",
}

#: сколько раз пользователь может просить «объясни» в одном подтверждении
_EXPLAIN_ROUNDS = 3


def _plain_draft(tool: Tool, args: dict[str, Any]) -> ApprovalDraft:
    """Заготовка подтверждения для инструмента без своей preview (§7)."""
    dargs = {key: str(value)[:120] for key, value in sorted(args.items())}
    return ApprovalDraft(
        kind=_KINDS.get(tool.spec.confirm, "write"),
        title=tool.spec.name,
        detail=", ".join(f"{key}={value}" for key, value in dargs.items()),
        args=dargs,
    )


def _explain_draft(
    tool: Tool, args: dict[str, Any], ctx: ToolContext, draft: ApprovalDraft
) -> ApprovalDraft:
    """«Объясни»: тот же вопрос, но с полным diff построчно (§7)."""
    fresh = tool.preview(args, ctx) if tool.preview else draft
    lines = tuple(fresh.lines) or tuple(
        f"{key}: {value}" for key, value in (fresh.args or draft.args).items()
    )
    return ApprovalDraft(
        kind=fresh.kind,
        title=fresh.title,
        detail=fresh.detail,
        lines=lines,
        remember=fresh.remember,
        args=fresh.args or draft.args,
    )


def _normalize(answer: Decision | str | None) -> Decision:
    if answer is None:
        return "no"
    text = str(answer).strip().lower()
    if text in {"yes", "y", "да", "д", "1"}:
        return "yes"
    if text in {"no", "n", "нет", "н", "esc", "escape", "0"}:
        return "no"
    if text in {"explain", "e", "объясни", "объяснить", "3"}:
        return "explain"
    if text in {"timeout", ""}:
        return "no"
    return "no"


def _domain_of(args: dict[str, Any]) -> str:
    """Хост из аргумента `url` — ключ политики «первый домен» (§7).

    Порт в ключ не входит: разрешение дают домену, а не порту — иначе каждый
    `https://host:8443` спрашивался бы заново (ADR-0016).
    """
    from urllib.parse import urlsplit

    with contextlib.suppress(Exception):
        return (urlsplit(str(args.get("url", ""))).hostname or "").lower()
    return ""


def _mask(text: str) -> str:
    """Секреты из вывода инструментов не попадают ни в речь, ни в историю (§7)."""
    from ..export import mask_secrets

    return mask_secrets(text)


__all__ = ["APPROVAL_PREFIX", "Outcome", "ToolRuntime", "_normalize"]
