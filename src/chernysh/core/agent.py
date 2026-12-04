"""Цикл агента (ТЗ §6.1–§6.3): история → запрос → стрим → запись ответа.

Модуль держит в себе только порядок шагов. Провайдер comes через
:class:`~chernysh.core.registry.ProviderRegistry`, резка на предложения — через
:class:`~chernysh.core.events.SentenceSplitter`, тексты — через ``i18n``; имён
провайдеров здесь нет (§17.4), печати — тоже (§17.1).

Что здесь происходит по §6.1:

1. реплика пользователя уходит в базу **до** запроса (§6.3 — ничего не теряется);
2. ``messages`` собирает :meth:`~chernysh.core.session.Sessions.context`:
   system-промпт первым, окно N=20, обрезка по токенам;
3. счёт токенов — у провайдера, если он умеет (``count_tokens``), иначе грубая
   оценка ``len//4`` в :meth:`Sessions.context` (§4, строка про ``token_count``);
4. ответ пишется в базу по окончании стрима, при отмене — частичным, с видом
   ``cancelled`` (§6.1 «остановлено»);
5. ``max_steps`` — потолок циклов с инструментами; сами инструменты исполняет
   :class:`~chernysh.core.tools.runtime.ToolRuntime` (§7), а здесь — порядок:
   вызов модели → исходы в историю → следующий запрос (§6.1).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from ..i18n import Translator, translator
from .capabilities import cache_key, probe
from .events import EventBus, SentenceSplitter, StreamProjector
from .provider import (
    Capabilities,
    ChatRequest,
    Delta,
    Finish,
    LLMProvider,
    Message,
    ProviderError,
    ProviderEvent,
    ToolCallEvent,
    ToolSpec,
    Usage,
    estimate_tokens,
)
from .registry import ProviderRegistry
from .session import (
    CONTEXT_MESSAGES,
    KIND_CANCELLED,
    KIND_TOOL_CALLS,
    KIND_TOOL_RESULT,
    Sessions,
    in_thread,
)
from .tools import ToolRuntime

if TYPE_CHECKING:  # pragma: no cover - только для mypy
    from .tools.runtime import Outcome

#: потолок токенов в запросе; ТЗ (§6.1) задаёт число сообщений, а не токены,
#: поэтому это настройка харнеса, а не требование
CONTEXT_TOKENS = 8000

#: ``max_tokens`` для explain-запроса (ТЗ §6.2)
EXPLAIN_MAX_TOKENS = 250

#: эти события не пишем в таблицу ``events`` (§6.3): дельты видны в ``sentence``
SKIP_RECORD = frozenset({"delta"})


@dataclass(slots=True)
class Turn:
    """Итог одного хода агента — что напечатать, чем записать, чем закончить.

    Attributes:
        text: полный текст ответа (пустой при ошибке до первого дельта).
        finish_reason: ``stop`` | ``length`` | ``cancelled`` | ``error``.
        prompt_tokens: токены запроса из ``usage`` провайдера (0 — если не сказал).
        completion_tokens: токены ответа.
        steps: сколько запросов сделано (1 без инструментов).
        error: ошибка провайдера, если ход прервался ею.
    """

    text: str = ""
    finish_reason: str = "stop"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    steps: int = 0
    error: ProviderError | None = field(default=None, repr=False)

    @property
    def ok(self) -> bool:
        return self.error is None and self.finish_reason != "error"


class Agent:
    """Один диалог, один шаг пользователя.

    Args:
        sessions: хранилище (§6.3) — пишет реплики и события.
        registry: провайдеры и профили (§4, §5).
        tr: переводчик; по умолчанию — локаль из конфига (§17.5).
        splitter: чанкер для предложений; ``None`` — только ``delta``.
        bus: шина событий; по умолчанию своя.
        max_steps: потолок циклов (§6.1.4); 0 — взять из конфига.
        context_tokens: потолок токенов истории (§6.1.2).
        stream: стримить ответ; ``False`` — один полный ответ (§4.1).
    """

    def __init__(
        self,
        sessions: Sessions,
        registry: ProviderRegistry,
        *,
        tr: Translator | None = None,
        splitter: SentenceSplitter | None = None,
        bus: EventBus | None = None,
        max_steps: int = 0,
        context_tokens: int = CONTEXT_TOKENS,
        window: int = CONTEXT_MESSAGES,
        stream: bool = True,
        runtime: ToolRuntime | None = None,
    ) -> None:
        self.sessions = sessions
        self.registry = registry
        #: инструменты (§7); ``None`` — модель просит, а исполнять нечем
        self.runtime = runtime
        self.tr = tr or translator(None)
        self.splitter = splitter
        self.bus = bus or EventBus()
        self.window = window
        #: 0 — значит «взять из конфига» при первом обращении (§5)
        self._max_steps = max_steps
        self._context_tokens = context_tokens
        self.stream = stream
        self._tools: list[ToolCallEvent] = []
        self._usage: Usage | None = None
        #: счётчик токенов отказался в этом диалоге — уходим на оценку (§6.1.1)
        self._count_dead = False
        #: приходил ли `finish_reason` в последнем стриме (§3: `done` обязан быть)
        self._saw_finish = False
        #: профили+модели, о деградации которых уже сказали (ADR-0013: один раз)
        self._noticed: set[str] = set()

    async def _announce_caps(
        self, client: LLMProvider, session_id: str, model: str, *, verifying: bool
    ) -> Capabilities:
        """Один раз на профиль+модель: проба по кэшу и озвученная деградация (§4.4).

        Кэш живёт в истории (ADR-0012), поэтому первый ход после `doctor --probe`
        не тратит запросов; если кэша нет — проба идёт сейчас и остаётся на сутки.
        Деградация сообщается **одной** фразой: четыре замечания подряд слепой
        человек слушал бы вместо ответа (§8 приоритеты, ADR-0013).

        Args:
            client: адаптер активного профиля.
            session_id: диалог — событие и запись истории привязываются к нему.
            model: модель профиля (ключ кэша §4.4).
            verifying: нужны ли результаты пробы этому ходу — инструменты модель
                получает только с ними (§4.4), без них проба платит запросом зря.

        Returns:
            Возможности, по которым строится запрос: итог пробы из кэша, а если
            кэша нет — объявление адаптера (§4.4).
        """
        cache = getattr(self.registry, "cache", None)
        profile = str(getattr(self.registry, "active_name", "") or "")
        if cache is None or not profile:
            # кэша проб нет (§4.4) — значит, верифицировать возможности нечем:
            # выдумывать деградацию права нет, отдаём объявление адаптера как есть
            return await client.capabilities()
        key_name = cache_key(profile, model)
        cached = cache.get(key_name)
        if cached is None:
            if not verifying:
                # пробовать незачем: инструменты модели не отдаются, а платим мы
                # запросом и задержкой (§4.4 — проба тогда, когда она что-то меняет)
                return await client.capabilities()
            # проба не бросает исключений: её итог — только будущий ответ клиента
            await probe(client, model=model, cache=cache)
            cached = cache.get(key_name)
        # итог пробы авторитетнее объявления адаптера (§4.4): кэш переживает
        # перезапуск, а `supports` в конфиге человек мог и не поправить
        caps = cached.capabilities if cached is not None else await client.capabilities()
        if key_name in self._noticed:
            return caps
        self._noticed.add(key_name)
        notes = caps.degraded_notes()
        if notes:
            text = "; ".join(self.tr.t(note) for note in notes)
            # §6.3: событие пишется в историю вместе с остальными — в «messages»
            # замечанию не место, оно ушло бы в промпт как реплика
            await self.bus.emit("notice", session_id, text=text, keys=notes)
        return caps

    @property
    def max_steps(self) -> int:
        """Потолок циклов с инструментами (§6.1.4)."""
        return self._max_steps or _agent_config().max_steps

    @property
    def context_tokens(self) -> int:
        """Потолок токенов истории в запросе (§6.1.1)."""
        return self._context_tokens or _agent_config().context_tokens

    # --- ход пользователя ----------------------------------------------------

    async def ask(self, session_id: str, text: str) -> Turn:
        """Спросить модель от имени диалога и записать ответ (§6.1).

        Args:
            session_id: диалог; создаётся, если его ещё нет.
            text: реплика пользователя.

        Returns:
            :class:`Turn` — текст и причины остановки.

        Raises:
            ProviderError: если провайдер ответил ошибкой (событие ``error``
                уже в шине, фронтенд только печатает ``spoken``).
        """
        await in_thread(self._ensure, session_id, title=text)
        await in_thread(self.sessions.append, session_id, "user", text)
        return await self._run(session_id)

    async def explain(self, session_id: str) -> Turn:
        """F9: «на чём основан ответ» (§6.2) — короткий запрос без инструментов.

        Ответ уходит событием ``explain`` в «ход работы» и не портит диалог: для
        пользователя объяснение — не реплика ассистента (§3).
        """
        prompt = self.tr.t("agent.explain")
        return await self._run(session_id, tail=prompt, max_tokens=EXPLAIN_MAX_TOKENS, store=False)

    # --- сборка запроса ------------------------------------------------------

    def system_prompt(self, session_id: str) -> str:
        """Системный промпт диалога: сохранённый или из каталога локали (§6.2)."""
        session = self.sessions.get(session_id)
        if session is not None and session.system_prompt:
            return session.system_prompt
        return self.tr.t("agent.system")

    def messages(self, session_id: str, system: str, *, tail: str = "") -> list[Message]:
        """``messages`` запроса: system первым, окно N, потолок токенов (§6.1.1).

        Окно и грубый потолок по оценке ``len//4`` считает :meth:`Sessions.context`;
        точной обрезкой по счёту провайдера занимается :meth:`_trim` — там, где есть
        у кого спросить (§4). Хвост (``tail``) — текущий вопрос, не режется никогда.
        """
        rows = self.sessions.context(
            session_id, window=self.window, system_prompt=system, max_tokens=self.context_tokens
        )
        if tail:
            rows = [*rows, Message(role="user", content=tail)]
        return rows

    # --- внутреннее ----------------------------------------------------------

    def _ensure(self, session_id: str, *, title: str = "") -> None:
        if self.sessions.get(session_id) is None:
            self.sessions.create(title[:60] or self.tr.t("cli.new_dialog"), session_id=session_id)

    async def _run(
        self,
        session_id: str,
        *,
        tail: str = "",
        max_tokens: int | None = None,
        store: bool = True,
    ) -> Turn:
        profile = self.registry.profile()
        model = profile.model
        client = self.registry.get()
        system = await in_thread(self.system_prompt, session_id)
        await in_thread(self.sessions.set_system_prompt, session_id, system)
        await in_thread(self.sessions.set_model, session_id, model)
        projector = StreamProjector(
            self.bus, session_id=session_id, tr=self.tr, model=model, splitter=self.splitter
        )
        # история диалога ведётся от этой метки (§6.3) — замечание о деградации
        # обязано попасть в неё, поэтому проба и `notice` идут после
        mark = self.bus.last_seq
        specs: list[ToolSpec] = (
            [tool.spec for tool in self.runtime.tools] if self.runtime is not None else []
        )
        caps = await self._announce_caps(client, session_id, model, verifying=bool(specs))
        # инструменты отправляем только если модель их умеет (§4.4): иначе она
        # их выдумывает, а исполнение чужих вызовов — это не деградация, а риск
        if specs and not caps.tools:
            specs = []
        turn = Turn()
        await projector.status("connecting")
        try:
            while True:
                turn.steps += 1
                rows = await in_thread(self.messages, session_id, system, tail=tail)
                rows = await self._trim(rows, client, budget=self.context_tokens)
                self._tools = []
                self._usage = None
                self._saw_finish = False
                req = ChatRequest(
                    model=model,
                    messages=rows,
                    stream=self.stream,
                    temperature=profile.temperature,
                    top_p=profile.top_p,
                    max_tokens=max_tokens or profile.max_tokens,
                    update_interval_ms=0,
                    tools=specs,
                )
                await projector.consume(self._watch(client.chat(req), projector))
                turn.prompt_tokens = self._usage.prompt if self._usage else 0
                turn.completion_tokens = self._usage.completion if self._usage else 0
                if not self._saw_finish and not self._tools:
                    # стрим оборвался без finish_reason: ход всё равно надо закрыть,
                    # иначе печать и терминал остаются ждать вечно (§3, §11)
                    await projector.done("stop")
                    break
                if not self._tools:
                    break
                if self.runtime is None or not specs:
                    # делать вид, что выполнили, запрещено (§6.2): честный отказ
                    await projector.error(
                        ProviderError("internal", i18n_key="agent.tools_unsupported"),
                        attempt=turn.steps,
                        total=self.max_steps,
                    )
                    # `done` обязателен: без него печатающий цикл ждёт завершения
                    # стрима вечно (§3, §11)
                    await projector.done("error")
                    turn.finish_reason = "error"
                    break
                if not await self._tool_round(session_id, turn.steps):
                    # `done` обязателен и здесь: без него печать ждёт стрим вечно (§3, §11)
                    await projector.done("error")
                    turn.finish_reason = "error"
                    break
        except asyncio.CancelledError:
            turn = await in_thread(self._save, session_id, projector, turn, cancelled=True)
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(self._stopped(projector))
            await in_thread(self._record, session_id, mark)
            raise
        except KeyboardInterrupt:
            # §6.1: Ctrl+C — тот же исход, что и Escape: черновик с пометкой
            turn = await in_thread(self._save, session_id, projector, turn, cancelled=True)
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(self._stopped(projector))
            await in_thread(self._record, session_id, mark)
            raise
        except ProviderError as err:
            turn.error = err
            turn.finish_reason = "error"
            await projector.error(err)
            await projector.done("error")
            await in_thread(self._record, session_id, mark)
            await projector.status("idle")
            raise
        if turn.steps >= self.max_steps and turn.finish_reason != "error":
            turn.finish_reason = "error"
            await projector.error(
                ProviderError("server", i18n_key="agent.max_steps", params={"n": self.max_steps})
            )
            await projector.done("error")
        turn = await in_thread(self._save, session_id, projector, turn, store=store)
        if not store and turn.text:
            await self.bus.emit("explain", session_id, text=turn.text)
        await in_thread(self._record, session_id, mark)
        await projector.status("idle")
        return turn

    async def _watch(
        self, stream: AsyncIterator[ProviderEvent], projector: StreamProjector
    ) -> AsyncIterator[ProviderEvent]:
        """Боковая ветка стрима: собрать ``tool_call`` и ``usage``, поднять статус.

        События проходят неизменными — проектор остаётся единственным местом,
        где из них делают ``Event`` (§3).
        """
        generating = False
        async for event in stream:
            if isinstance(event, Delta) and not generating:
                generating = True
                await projector.status("generating")
            elif isinstance(event, ToolCallEvent):
                self._tools.append(event)
            elif isinstance(event, Finish):
                self._saw_finish = True
            elif isinstance(event, Usage):
                self._usage = event
            yield event

    async def _trim(
        self, rows: list[Message], client: LLMProvider, *, budget: int
    ) -> list[Message]:
        """Обрезать историю по токенам провайдера, если он их считает (§6.1.1).

        Счётчик — вспомогательный, а не обязательный: на этой машине
        `POST /tokens/count` отдаёт 403 от nginx (замер 2026-12-04), и из-за него
        диалог обязан не умирать: берём грубую оценку `estimate_tokens` (§4.3) и
        больше в этом диалоге счётчик не зовём.
        """
        if not rows:
            return rows
        count = await self._count(client, rows)
        if count is None:
            count = estimate_tokens("".join(row.content for row in rows))
        if count <= budget:
            return rows
        kept = list(rows)
        while len(kept) > 2:
            del kept[1]  # system первый, последний вопрос — всегда
            recount = await self._count(client, kept)
            if recount is None:
                recount = estimate_tokens("".join(row.content for row in kept))
            if recount <= budget:
                break
        return kept

    async def _count(self, client: LLMProvider, rows: list[Message]) -> int | None:
        """Токены провайдера; отказ счётчика не ошибка хода (§17.3, §6.1.1)."""
        if self._count_dead:
            return None
        try:
            return await client.count_tokens(rows)
        except ProviderError:
            # молча: пользователь не должен слышать про внутреннюю страховку
            self._count_dead = True
            return None

    async def _tool_round(self, session_id: str, step: int) -> bool:
        """Исполнить вызовы модели и положить исходы в историю (§6.1).

        Args:
            session_id: диалог.
            step: номер цикла — он же ``tool_call.step`` (§3).

        Returns:
            ``False`` только если продолжать бессмысленно: модель позвала
            инструмент, которого нет, и второй круг даст тот же ответ.
            Отказ песочницы или неподтверждённое действие — ``True``: по §7 это
            результат, который надо вернуть модели, чтобы она объяснила его
            человеку (без `done` на выходе печатающий цикл виснет, §11).
        """
        runtime = cast("ToolRuntime", self.runtime)
        calls = [event.call for event in self._tools]
        unknown = sum(1 for call in calls if runtime.get(call.name) is None)
        # ассистентская реплика с вызовами: без неё `role=tool` в следующем
        # запросе висит в воздухе и провайдеры его отвергают (§4.1)
        await in_thread(
            self.sessions.append,
            session_id,
            "assistant",
            "",
            kind=KIND_TOOL_CALLS,
            meta={"tool_calls": [call.model_dump(mode="json") for call in calls]},
        )
        outcomes: list[Outcome] = await runtime.execute(calls, step=step)
        for outcome in outcomes:
            message = outcome.message
            if message is None:
                continue
            await in_thread(
                self.sessions.append,
                session_id,
                message.role,
                message.content,
                kind=KIND_TOOL_RESULT,
                meta={
                    "tool_call_id": message.tool_call_id or outcome.call.id,
                    "name": message.name or outcome.call.name,
                    "ok": outcome.result.ok,
                    "code": outcome.result.code,
                    "decision": outcome.decision,
                    "elapsed_ms": outcome.result.elapsed_ms,
                },
            )
        return bool(outcomes) and unknown < len(calls)

    def _save(
        self,
        session_id: str,
        projector: StreamProjector,
        turn: Turn,
        *,
        cancelled: bool = False,
        store: bool = True,
    ) -> Turn:
        """Записать ответ; при отмене — черновиком с пометкой «остановлено» (§6.1)."""
        text = projector.text
        turn.text = text
        if cancelled:
            turn.finish_reason = "cancelled"
        elif turn.finish_reason != "error":
            # причина могла быть выставлена ранее: ошибка не перетирается ``stop``
            turn.finish_reason = projector.state.finish_reason
        if text and store:
            self.sessions.append(
                session_id,
                "assistant",
                text,
                kind=KIND_CANCELLED if cancelled else "text",
                tokens_in=turn.prompt_tokens,
                tokens_out=turn.completion_tokens,
                meta={"model": projector.state.model, "steps": turn.steps},
            )
        return turn

    async def _stopped(self, projector: StreamProjector) -> None:
        await projector.status("cancelled")
        await projector.done("cancelled")

    def _record(self, session_id: str, mark: int) -> None:
        """События хода — в таблицу ``events`` (§6.3): из них растёт «ход работы»."""
        for event in self.bus.history():
            if event.seq <= mark or event.type in SKIP_RECORD:
                continue
            self.sessions.append_event(
                session_id, event.type, _plain_payload(event.payload), seq=event.seq, when=event.ts
            )


def _plain_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Сцедить payload к JSON-совместимому виду (в базе — текст)."""
    return {
        str(k): v if isinstance(v, (str, int, float, bool, type(None))) else str(v)
        for k, v in payload.items()
    }


def _agent_config() -> Any:
    from chernysh import config

    return config.load_settings().agent


__all__ = [
    "CONTEXT_TOKENS",
    "EXPLAIN_MAX_TOKENS",
    "SKIP_RECORD",
    "Agent",
    "Turn",
]
