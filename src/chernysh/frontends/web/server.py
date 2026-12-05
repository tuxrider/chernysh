"""Веб-фронтенд (ТЗ §10): сервер Starlette и события шины как SSE.

Здесь нет ни грамма логики агента (§17.8): маршруты, сериализация событий §3,
раздача статики и пересылка решения пользователя в :class:`ToolRuntime`. Одна
страница, без сборщика и фреймворков — как требует §10.1, потому что окно должно
пережить NVDA/Orca без сюрпризов: чем меньше кода в браузере, тем меньше того,
что скринридер читает неправильно.

Транспорт (§10.1): ``GET /api/events`` (SSE), ``POST /api/message``,
``POST /api/decision``, ``GET /api/sessions``, ``GET /api/keys``. Остановку по
``Esc`` (§9) список §10.1 не перечисляет — добавлен ``POST /api/stop``
(§19, ADR-0024).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import queue
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ...a11y.announce import pane_summary
from ...a11y.chunker import Chunker
from ...a11y.keys import Action, commands, help_lines, hint, keys_for
from ...config import Settings, data_db_path, load_settings
from ...core.agent import Agent
from ...core.capabilities import SettingCache
from ...core.events import Event
from ...core.registry import ProviderRegistry
from ...core.session import KIND_TOOL_CALLS, KIND_TOOL_RESULT, Entry, Sessions
from ...core.tools import APPROVAL_TIMEOUT_S, ToolContext, ToolRuntime, clean_env, default_tools
from ...i18n import Translator, translator

#: каталог статики рядом с модулем (§2: `frontends/web/static/…`)
STATIC_DIR = Path(__file__).parent / "static"

#: поля события, которые уходят в браузер (§3); лишнее — в `payload`
EVENT_FIELDS = ("seq", "type", "session_id", "ts")

#: так же, как в line-mode: `1`/`да`/`y` — принять, пустая строка — отказ (§7)
DECISIONS: dict[str, str] = {
    "1": "yes",
    "2": "no",
    "3": "explain",
    "yes": "yes",
    "no": "no",
    "explain": "explain",
    "y": "yes",
    "n": "no",
    "д": "yes",
    "да": "yes",
    "н": "no",
    "нет": "no",
    "объясни": "explain",
    "объяснить": "explain",
    "esc": "no",
    "escape": "no",
    "": "no",
}


#: форматы выгрузки §6.3 — те же, что умеет `core/export.py`
FORMATS = frozenset({"md", "txt", "html"})

#: как часто молчаливый SSE греется комментарием (§10.1, §18)
KEEPALIVE_S = 15.0

#: панели окна в порядке §10.1; подписи — из i18n, не из JS (§17.5)
PANES: tuple[tuple[str, str], ...] = (
    ("sessions", "pane.sessions"),
    ("dialog", "pane.dialog"),
    ("trace", "pane.trace"),
    ("answer", "pane.answer"),
)


class MissingWebExtra(RuntimeError):
    """Не поставлен extra `web`: окно не поднять, но CLI живёт (§5, §17.6)."""


def page_html(app: WebApp) -> str:
    """Страница с темой, масштабом и языком из конфига (§10.3 п. 10, §17.5).

    `index.html` остаётся статическим файлом — сборщик не нужен (§10.1); сервер
    подставляет только три значения в тег `<html>`: `lang` (от него зависит,
    каким голосом скринридер читает текст), `data-theme` (`ui.theme`) и
    `--font-scale` (`ui.font_scale`). Другого места, где конфиг влиял бы на
    разметку, нет.
    """
    ui = getattr(getattr(app, "settings", None), "ui", None)
    lang = str(getattr(ui, "locale", "ru") or "ru")
    theme = str(getattr(ui, "theme", "high-contrast") or "high-contrast")
    scale = float(getattr(ui, "font_scale", 1.0) or 1.0)
    raw = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    return raw.replace(
        '<html lang="ru">',
        f'<html lang="{lang}" data-theme="{theme}" style="--font-scale: {scale:g}">',
        1,
    )


def sse_frame(event: Event) -> str:
    """Одно событие §3 в кадре SSE: имя типа + JSON.

    `id:` ставится по ``seq`` — так браузер восстановит поток после
    переподключения, не пропустив событие (§10.4: «ошибка сети» переозвучивается,
    а не теряется).
    """
    body: dict[str, Any] = {
        "seq": event.seq,
        "session": event.session_id,
        "ts": event.ts.isoformat() if hasattr(event.ts, "isoformat") else str(event.ts),
        **event.payload,
    }
    return f"event: {event.type}\nid: {event.seq}\ndata: {json.dumps(body, ensure_ascii=False)}\n\n"


def keys_document(tr: Translator) -> dict[str, Any]:
    """Карта клавиш §9 для поверхности web — тот же источник, что и CLI-справка.

    Браузер не заводит второй список клавиш: обработчики строятся из ответа
    ``/api/keys`` (§9, ADR-0009), а подсказки приходят переводом с сервера, чтобы
    в окне и в терминале звучали одни и те же фразы (§17.5).
    """
    actions = [
        {
            "action": action.value,
            "keys": [str(key) for key in keys_for(action, "web")],
            "hint": hint(action, tr),
        }
        for action in Action
        if keys_for(action, "web")
    ]
    return {
        "surface": "web",
        # единственные строки, которые знает клиент: подсказки и отказы; своих
        # литералов в JS нет — иначе en-локаль молча говорила бы по-русски (§17.5)
        "ui": {
            "nothing_to_repeat": tr.t("chat.nothing_to_repeat"),
            "choose_provider": tr.t("chat.choose_provider"),
        },
        "actions": actions,
        "panes": [
            {"id": ident, "label": tr.t(key), "hotkey": _pane_key(ident, tr)}
            for ident, key in PANES
        ],
        "commands": [f"/{command.name}" for command in commands()],
    }


def _pane_key(ident: str, tr: Translator) -> str:
    """Горячая клавиша панели (`Alt+1…4`) — та же карта, что в CLI-справке (§9)."""
    action = {
        "sessions": Action.PANE_DIALOGS,
        "dialog": Action.PANE_DIALOG,
        "trace": Action.PANE_TRACE,
        "answer": Action.PANE_ANSWER,
    }.get(ident)
    if action is None:
        return ""
    found = keys_for(action, "web")
    return str(found[0]) if found else ""


class WebApp:
    """Один активный диалог окна: агент, решения подтверждений, поток событий.

    Args:
        agent: собранный :class:`~chernysh.core.agent.Agent` (§6.1).
        sessions: хранилище диалогов (§6.3).
        tr: переводчик — строки живут на сервере (§17.5).
        session_id: активный диалог; пусто — создать новый.
        approvals: куда ложить ответ пользователя; по своей очереди работает
            :meth:`approve` (её зовёт `ToolRuntime` в рабочем потоке, §7).
        clock: часы для теста таймаута подтверждения (§14).
    """

    def __init__(
        self,
        *,
        agent: Agent,
        sessions: Sessions,
        tr: Translator,
        session_id: str = "",
        approval_timeout_s: int = APPROVAL_TIMEOUT_S,
        settings: Settings | None = None,
    ) -> None:
        self.agent = agent
        self.sessions = sessions
        self.tr = tr
        #: конфиг нужен окну только для темы, масштаба и `lang` (§10.3 п. 10)
        self.settings = settings
        self.dialog = session_id or sessions.create(tr.t("pane.dialog"))
        self.approval_timeout_s = approval_timeout_s
        self._approvals: queue.Queue[str] = queue.Queue()
        self._task: asyncio.Task[Any] | None = None
        self._sender: asyncio.Task[None] | None = None
        self._cancel_requested = False
        #: «кратко → обычно → подробно» для `F8` (§9): карточки инструментов
        #: звучат только на `detailed` (§10.4)
        self.verbosity = str(getattr(getattr(settings, "speech", None), "verbosity", "normal"))
        #: рантайм инструментов (§7); ``None`` — окно без них
        self.runtime: ToolRuntime | None = None

    def spawn(self, text: str) -> None:
        """Запустить ход фоном: HTTP отвечает сразу, события приходят в SSE (§10.1).

        Ссылка на задачу хранится в приложении: иначе сборщик мусора волен снять
        её с half-done стримом, а окно останется с «Генерирую…» навсегда.
        """
        self._sender = asyncio.create_task(self.send(text))

    @classmethod
    def create(
        cls,
        settings: Settings | None = None,
        *,
        sessions: Sessions | None = None,
        registry: ProviderRegistry | None = None,
        tools: bool = True,
        sandbox: str = "",
        approve: str = "",
        session: str = "",
    ) -> WebApp:
        """Собрать окно из конфига теми же блоками, что и line-mode (§17.8).

        Ни агента, ни хранения, ни политик подтверждений здесь неduplicate: берутся
        :class:`Agent`, :class:`Sessions` и :class:`ToolRuntime` — отличается лишь
        то, чем читают ввод (§11 против §10).
        """
        conf = settings if settings is not None else load_settings()
        tr = translator(conf.ui.locale)
        store = sessions if sessions is not None else Sessions(data_db_path())
        providers = (
            registry if registry is not None else ProviderRegistry(conf, cache=SettingCache(store))
        )
        app = cls(
            agent=Agent(store, providers, tr=tr, splitter=Chunker()),
            sessions=store,
            tr=tr,
            session_id=session,
            settings=conf,
        )
        if tools:
            app.attach_tools(sandbox=sandbox, approve=approve or conf.agent.approve)
        return app

    def attach_tools(self, *, sandbox: str = "", approve: str = "always") -> ToolRuntime:
        """Подключить инструменты §7; подтверждение спрашивает у окна (§7, §10.4)."""
        conf = getattr(self.agent.registry, "settings", None)
        default = getattr(getattr(conf, "agent", None), "sandbox_root", ".") or "."
        root = Path(sandbox or default).expanduser().resolve()
        runtime = ToolRuntime(
            default_tools(self.tr),
            ToolContext(sandbox=root, tr=self.tr, env=clean_env(), session_id=self.dialog),
            bus=self.agent.bus,
            tr=self.tr,
            approver=self.approve,
            approve_mode=approve,
            approval_timeout_s=self.approval_timeout_s,
        )
        self.agent.runtime = runtime
        self.runtime = runtime
        return runtime

    # --- подтверждения (§7) --------------------------------------------------

    def approve(self, request: Any) -> str:
        """Ждать ответа окна; таймаут — «нет», той же дорогой, что в line-mode.

        Вызывается из рабочего потока (`ToolRuntime._ask`), поэтому блокировка
        допустима: цикл событий её не видит.
        """
        try:
            answer = self._approvals.get(timeout=self.approval_timeout_s)
        except queue.Empty:
            return "no"
        return DECISIONS.get(answer.strip().lower(), "no")

    # --- ход -----------------------------------------------------------------

    async def send(self, text: str) -> None:
        """Начать ход; повторный вызов до конца хода — отменяет предыдущий (§9)."""
        if self._task is not None and not self._task.done():
            await self.stop()
        self._approvals = queue.Queue()
        dialog = self.dialog
        task = asyncio.create_task(self.agent.ask(dialog, text))
        self._task = task
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.shield(task)
        self._task = None

    async def stop(self) -> None:
        """Остановить генерацию (`Esc`, §9): задача снимается, черновик сохраняет ядро."""
        self._cancel_requested = True
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._cancel_requested = False

    async def decide(self, answer: str) -> bool:
        """Передать ответ подтверждения; ``False`` — очередь уже закрыта ходами."""
        self._approvals.put_nowait(answer)
        return True

    # --- история -------------------------------------------------------------

    def dialog_list(self) -> list[dict[str, Any]]:
        """Диалоги для панели «Диалоги» (§10.1)."""
        return [
            {
                "id": row.id,
                "title": row.title,
                "model": row.model,
                "updated": row.updated_at,
                "current": row.id == self.dialog,
            }
            for row in self.sessions.dialogs(limit=50)
        ]

    def entries(self, session_id: str = "") -> list[dict[str, Any]]:
        """Сообщения диалога — чтобы окно открылось с историей (шаг 10 П‑1)."""
        rows: list[Entry] = self.sessions.entries(session_id or self.dialog)
        return [
            {
                "id": row.id,
                "role": row.role,
                "content": row.content,
                "kind": row.kind,
                "cancelled": row.cancelled,
            }
            for row in rows
        ]

    def summary(self, pane: str) -> str:
        """Сводка панели для `#announcer` (§10.3 п. 6) — из хранилища и шины.

        Считается по фактическим записям, а не по счётчикам вкладки: иначе
        переключённая между двумя окнами вкладка врала бы о «двух шагах», которых
        уже нет.
        """
        tr = self.tr
        if pane == "sessions":
            rows = self.sessions.dialogs(limit=50)
            return pane_summary("dialog", tr, entries=len(rows))
        if pane == "answer":
            sentences = sum(1 for event in self.agent.bus.history() if event.type == "sentence")
            return pane_summary("answer", tr, sentences=sentences)
        if pane == "dialog":
            return pane_summary("dialog", tr, entries=len(self.sessions.entries(self.dialog)))
        rows = self.sessions.entries(self.dialog)
        steps = sum(1 for row in rows if row.kind == KIND_TOOL_CALLS)
        errors = sum(
            1 for row in rows if row.kind == KIND_TOOL_RESULT and not row.meta.get("ok", True)
        )
        return pane_summary("trace", tr, steps=steps, errors=errors)

    def sessions_summary(self) -> str:
        """Сводка панели «Диалоги» для `#announcer` (§10.3 п. 6, §17.5)."""
        rows = self.sessions.dialogs(limit=50)
        return self.tr.t(
            "speech.panel_summary",
            pane=self.tr.t("pane.sessions"),
            summary=self.tr.count("unit.entry", len(rows)),
        )

    def provider_list(self) -> dict[str, Any]:
        """Профили и активный — `F4` без перезапуска (§5, §9, шаг 13 П‑1)."""
        registry = self.agent.registry
        settings = getattr(registry, "settings", None)
        providers = dict(getattr(settings, "providers", {})) if settings is not None else {}
        raw = getattr(registry, "active_name", "")
        active = str(raw() if callable(raw) else raw)
        rows = [
            {"name": name, "kind": profile.kind, "model": profile.model}
            for name, profile in providers.items()
        ]
        model = providers[active].model if active in providers else ""
        return {
            "active": active,
            "providers": rows,
            # та же фраза, что печатает `/provider X` в line-mode (§17.5)
            "spoken": self.tr.t("chat.provider_now", name=active, model=model),
        }

    def select_provider(self, name: str) -> dict[str, Any]:
        """Сменить профиль — тот же путь, что `/provider` в CLI (§9).

        Неизвестное имя возвращает отказ фразой, а не исключением: в окне список
        выбирает человек, и молча оставить его на старом профиле значит соврать
        (§17.6).
        """
        registry = self.agent.registry
        settings = getattr(registry, "settings", None)
        known = list(getattr(settings, "providers", {})) if settings is not None else []
        if not known:
            return {"error": "unknown", "spoken": self.tr.t("chat.no_profile", name=name)}
        if name not in known:
            return {"error": "unknown", "spoken": self.tr.t("chat.no_profile", name=name)}
        if settings is not None:
            settings.provider.active = name
        registry.select(name)
        return self.provider_list()

    def help_lines(self) -> list[str]:
        """Строки `F1` — те же, что печатает и озвучивает CLI (§9, §11)."""
        return list(help_lines("web", self.tr))

    def cycle_verbosity(self) -> dict[str, Any]:
        """`F8`: кратко → обычно → подробно (§9); фраза приходит с сервера."""
        order = ["brief", "normal", "detailed"]
        current = str(getattr(self, "verbosity", "normal") or "normal")
        wanted = order[(order.index(current) + 1) % len(order)] if current in order else "normal"
        self.verbosity = wanted
        return {"mode": wanted, "spoken": self.tr.t("chat.verbosity_now", mode=wanted)}

    def status(self) -> dict[str, Any]:
        """Шапка окна (§10.1: модель · токены · баланс · состояние).

        Профиль и модель — из конфига, токены — из последнего события `usage`,
        состояние — из последнего `status`. Баланс на тарифе PERS не отдаётся
        (ADR-0025), поэтому поле всегда ``None``: интерфейс говорит «нет данных»,
        а не спрашивает эндпоинт на каждый опрос и не врёт про тариф.
        """
        settings = getattr(self.agent.registry, "settings", None)
        events = self.agent.bus.history()
        usage = next((event for event in reversed(events) if event.type == "usage"), None)
        state = next((event for event in reversed(events) if event.type == "status"), None)
        profile = settings.active_name() if settings is not None else ""
        model = ""
        if settings is not None:
            with contextlib.suppress(Exception):
                model = settings.profile(profile).model
        payload = state.payload if state is not None else None
        dialog_rows = self.sessions.entries(self.dialog)
        return {
            "profile": profile,
            "model": model,
            "session": self.dialog,
            "tokens": dict(usage.payload) if usage is not None else {},
            "state": str((payload or {}).get("state", "idle")),
            "balance": None,
            # строка та же, что печатает `/status` в line-mode (§9, §17.5)
            "spoken": " ".join(
                (
                    self.tr.t("chat.status_provider", name=profile, model=model),
                    self.tr.t("chat.status_dialog", id=self.dialog, n=len(dialog_rows)),
                )
            ),
        }

    def export(self, fmt: str = "md", session_id: str = "") -> str:
        """Выгрузка диалога (§6.3) — тот же код, что в CLI, с маскировкой секретов."""
        kind = fmt if fmt in FORMATS else "md"
        return self.sessions.export(session_id or self.dialog, kind)  # type: ignore[arg-type]

    def new_dialog(self) -> str:
        """Начать новый диалог (`Ctrl+N`, §9) и переключиться на него."""
        self.dialog = self.sessions.create(self.tr.t("pane.dialog"))
        return self.dialog

    # --- SSE -----------------------------------------------------------------

    async def stream(
        self,
        *,
        limit: int = 0,
        disconnected: Callable[[], Awaitable[bool]] | None = None,
    ) -> AsyncIterator[str]:
        """Транслировать шину в SSE, пока жива вкладка (§10.1).

        Подписка снимается в ``finally``: иначе после каждой закрытой вкладки в
        шине остаётся очередь. Выход — по закрытию соединения (``disconnected``)
        или по ``limit`` (нужен тестам: `ASGITransport` буферизует ответ, и
        бесконечный поток вешал бы прогон). Пауза в :data:`KEEPALIVE_S` отдаёт
        комментарий: молчаливое соединение прокси считают мёртвым (§18).
        """
        bus = self.agent.bus
        box = bus.subscribe()
        sent = 0
        try:
            yield ": ready\n\n"
            while limit == 0 or sent < limit:
                if disconnected is not None and await disconnected():
                    return
                try:
                    event = await asyncio.wait_for(box.get(), timeout=KEEPALIVE_S)
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                sent += 1
                yield sse_frame(event)
        finally:
            bus.unsubscribe(box)


def create_app(app: WebApp, *, tr: Translator | None = None) -> Starlette:
    """Собрать Starlette-приложение поверх готового :class:`WebApp`.

    Фабрика, а не модульный синглтон (§2): тесты поднимают приложение на
    ``httpx.ASGITransport`` без портов и потоков, а `chernysh web` передаёт сюда
    уже собранный агент с профильными настройками.
    """
    translator = tr or app.tr

    async def root(_: Any) -> Response:
        return Response(
            page_html(app),
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    async def keys(_: Any) -> Response:
        return JSONResponse(keys_document(translator))

    async def sessions_list(_: Any) -> Response:
        rows = await asyncio.to_thread(app.dialog_list)
        summary = await asyncio.to_thread(app.sessions_summary)
        return JSONResponse(
            {
                "sessions": rows,
                "current": app.dialog,
                "summary": summary,
                # история текущего диалога идёт сюда же: перезагрузка окна должна
                # показать её без отдельного маршрута (шаг 10 П‑1)
                "messages": await asyncio.to_thread(app.entries),
            }
        )

    async def open_session(request: Any) -> Response:
        body = await request.json()
        wanted = str(body.get("id", ""))
        found = await asyncio.to_thread(app.sessions.get, wanted)
        if found is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        app.dialog = wanted
        return JSONResponse({"current": wanted, "messages": app.entries(wanted)})

    async def post_message(request: Any) -> Response:
        body = await request.json()
        text = str(body.get("text", "")).strip()
        if not text:
            return JSONResponse({"error": "empty"}, status_code=422)
        app.spawn(text)
        return JSONResponse({"accepted": True}, status_code=202)

    async def post_decision(request: Any) -> Response:
        body = await request.json()
        await app.decide(str(body.get("answer", "")))
        return JSONResponse({"accepted": True})

    async def post_stop(_: Any) -> Response:
        await app.stop()
        return JSONResponse({"stopped": True})

    async def summary(request: Any) -> Response:
        pane = request.query_params.get("pane", "trace")
        spoken = await asyncio.to_thread(app.summary, pane)
        return JSONResponse({"pane": pane, "spoken": spoken})

    async def status(_: Any) -> Response:
        return JSONResponse(await asyncio.to_thread(app.status))

    async def export(request: Any) -> Response:
        fmt = request.query_params.get("fmt", "md")
        fmt = fmt if fmt in FORMATS else "md"
        body = await asyncio.to_thread(app.export, fmt)
        media = {"html": "text/html", "txt": "text/plain"}.get(fmt, "text/markdown")
        return Response(
            body,
            media_type=f"{media}; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="chernysh-{app.dialog}.{fmt}"'},
        )

    async def new_dialog(_: Any) -> Response:
        sid = await asyncio.to_thread(app.new_dialog)
        return JSONResponse({"current": sid})

    async def providers(request: Request) -> Response:
        if request.method == "POST":
            body = await request.json()
            result = await asyncio.to_thread(app.select_provider, str(body.get("name", "")))
            return JSONResponse(result, status_code=404 if result.get("error") else 200)
        return JSONResponse(await asyncio.to_thread(app.provider_list))

    async def help_page(_: Any) -> Response:
        return JSONResponse({"lines": await asyncio.to_thread(app.help_lines)})

    async def verbosity(_: Any) -> Response:
        return JSONResponse(await asyncio.to_thread(app.cycle_verbosity))

    async def events(request: Request) -> Response:
        return StreamingResponse(
            app.stream(disconnected=request.is_disconnected),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    routes = [
        Route("/", root),
        Route("/api/keys", keys),
        Route("/api/sessions", sessions_list),
        Route("/api/sessions/open", open_session, methods=["POST"]),
        Route("/api/message", post_message, methods=["POST"]),
        Route("/api/decision", post_decision, methods=["POST"]),
        Route("/api/stop", post_stop, methods=["POST"]),
        Route("/api/summary", summary),
        Route("/api/providers", providers, methods=["GET", "POST"]),
        Route("/api/help", help_page),
        Route("/api/verbosity", verbosity, methods=["POST"]),
        Route("/api/status", status),
        Route("/api/export", export),
        Route("/api/sessions/new", new_dialog, methods=["POST"]),
        Route("/api/events", events),
        Mount("/static", StaticFiles(directory=STATIC_DIR), name="static"),
    ]
    return Starlette(routes=routes)


def serve(app: WebApp, *, host: str = "127.0.0.1", port: int = 8765) -> None:
    """Поднять окно (`chernysh web`, §15: ярлык «Chernysh (окно)»).

    Импорт uvicorn ленивый: CLI и тесты не должны тянуть серверный стек (§17.2),
    а без extra `web` поднимается понятный отказ, а не трейсбек (§17.6).
    """
    try:
        import uvicorn
    except ImportError as exc:  # pragma: no cover - окружение без extra `web`
        raise MissingWebExtra from exc
    uvicorn.run(create_app(app), host=host, port=port, log_level="warning")


__all__ = [
    "DECISIONS",
    "EVENT_FIELDS",
    "PANES",
    "STATIC_DIR",
    "MissingWebExtra",
    "WebApp",
    "create_app",
    "keys_document",
    "page_html",
    "serve",
    "sse_frame",
]
