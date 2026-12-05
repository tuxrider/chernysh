"""Веб-фронтенд (ТЗ §10): маршруты, DOM-скелет, политика живых регионов.

Сервер поднимается на :class:`httpx.ASGITransport` — без портов, потоков и
`uvicorn`, поэтому тест идёт в обычном прогоне (§14). Агент — та же заглушка,
что и в контрактных тестах: у web не должно быть своей логики (§17.8).
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import httpx
import pytest

from chernysh.a11y.keys import help_lines
from chernysh.config import ProviderProfile, Settings
from chernysh.core.agent import Agent
from chernysh.core.events import Event
from chernysh.core.provider import Delta, Finish, utc_now
from chernysh.core.registry import ProviderRegistry
from chernysh.core.session import Sessions
from chernysh.frontends.web import (
    WebApp,
    create_app,
    keys_document,
    page_html,
    sse_frame,
)
from chernysh.i18n import translator
from tests.helpers import run
from tests.test_agent import StubProvider, _StubRegistry

RU = "ru"
STATIC = Path("src/chernysh/frontends/web/static")


def make_app(tmp_path: Path, events: list[Any] | None = None) -> tuple[WebApp, StubProvider]:
    """Веб-приложение на заглушке провайдера с настоящим хранилищем (§14)."""
    store = Sessions(tmp_path / "data.db")
    provider = StubProvider(events or [Delta(text="Есть ответ."), Finish()])
    agent = Agent(store, _StubRegistry(provider), tr=translator(RU))  # type: ignore[arg-type]
    return WebApp(agent=agent, sessions=store, tr=translator(RU)), provider


def with_client(tmp_path: Path, work: Callable[[httpx.AsyncClient], Awaitable[Any]]) -> Any:
    """Прогнать корутину против ASGI-клиента — без реального сокета (§14)."""
    app, _ = make_app(tmp_path)

    async def go() -> Any:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(app)), base_url="http://t"
        ) as client:
            return await work(client)

    return run(go())


# --- статика и DOM-скелет (§10.2) -------------------------------------------


def test_index_has_the_required_skeleton(tmp_path: Path) -> None:
    # Act
    # пробелы в разметке не проверяем — только наличие атрибутов (§10.2)
    html = " ".join(with_client(tmp_path, lambda client: _body(client, "/")).split())

    # Assert: обязательный DOM §10.2 — по идентификаторам и атрибутам
    for needle in (
        '<a class="skip" href="#prompt">',
        '<header role="banner">',
        'id="conn" role="status" aria-live="off"',
        '<nav id="sessions" aria-labelledby="h-sessions" tabindex="0">',
        '<main id="dialog" aria-labelledby="h-dialog" tabindex="0">',
        'id="messages" role="log" aria-live="off" aria-relevant="additions"',
        '<label for="prompt">',
        'id="prompt" aria-describedby="hint"',
        '<button type="submit">',
        '<section id="trace" aria-labelledby="h-trace" tabindex="0">',
        '<section id="answer" aria-labelledby="h-answer" tabindex="0">',
        'id="announcer" role="status" aria-live="polite"',
        'id="alerts" role="alert" aria-live="assertive"',
        'id="approval" role="alertdialog" aria-modal="true"',
    ):
        assert needle in html, needle


async def _body(client: httpx.AsyncClient, path: str) -> str:
    response = await client.get(path)
    return response.text


def test_exactly_one_polite_region_at_start(tmp_path: Path) -> None:
    """§10.3 п. 1–2: на старте живая панель одна — это `#announcer`."""
    # Act
    html = with_client(tmp_path, lambda client: _body(client, "/"))

    # Assert
    assert html.count('aria-live="polite"') == 1
    assert html.count('aria-live="assertive"') == 1
    assert html.count('aria-live="off"') == 4  # #conn, #messages, #trace, #answer


def test_static_assets_are_served(tmp_path: Path) -> None:
    # Act / Assert: три файла без сборщика (§10.1)
    assert with_client(tmp_path, lambda client: _status(client, "/static/app.js")) == 200
    assert with_client(tmp_path, lambda client: _status(client, "/static/app.css")) == 200


async def _status(client: httpx.AsyncClient, path: str) -> int:
    return (await client.get(path)).status_code


def test_no_div_buttons_and_no_label_standing_in_for_text() -> None:
    """§17.7: никаких `div`-кнопок и `aria-label` вместо видимого текста."""
    # Arrange
    html = (STATIC / "index.html").read_text(encoding="utf-8")

    # Act / Assert
    assert 'role="button"' not in html
    assert "aria-label=" not in html
    assert "<button" in html


def test_css_honours_reduced_motion_and_focus(tmp_path: Path) -> None:
    """§10.3 п. 9–10: фокус виден, движение отключается, шрифт не мельчает."""
    # Arrange
    css = (STATIC / "app.css").read_text(encoding="utf-8")

    # Act / Assert
    assert ":focus-visible" in css
    assert "outline: 3px" in css
    assert "prefers-reduced-motion" in css
    assert "var(--font-scale" in css


# --- карта клавиш (§9, единый источник) --------------------------------------


def test_keys_document_follows_the_shared_map() -> None:
    # Act
    doc = keys_document(translator(RU))

    # Assert: только то, что есть на поверхности web (§9)
    by_action = {item["action"]: item for item in doc["actions"]}
    assert "F6" in by_action["next-pane"]["keys"]
    assert "Alt+1" in by_action["pane-dialogs"]["keys"]
    assert "Ctrl+Enter" in by_action["send"]["keys"]
    assert "Esc" in by_action["stop"]["keys"]
    assert [pane["id"] for pane in doc["panes"]] == ["sessions", "dialog", "trace", "answer"]
    assert doc["panes"][0]["label"] == "Диалоги"
    assert all(item["hint"] for item in doc["actions"])
    assert "Enter" not in by_action["send"]["keys"]  # в web отправка — Ctrl+Enter (§9)


# --- маршруты ----------------------------------------------------------------


def test_sessions_route_lists_dialogs(tmp_path: Path) -> None:
    # Act
    data = with_client(tmp_path, lambda client: _json(client, "/api/sessions"))

    # Assert
    assert data["current"]
    assert any(row["id"] == data["current"] for row in data["sessions"])


async def _json(client: httpx.AsyncClient, path: str) -> dict[str, Any]:
    return (await client.get(path)).json()


def test_open_unknown_session_is_404(tmp_path: Path) -> None:
    # Act
    status = with_client(
        tmp_path, lambda client: _post_status(client, "/api/sessions/open", {"id": "нету"})
    )

    # Assert
    assert status == 404


async def _post_status(client: httpx.AsyncClient, path: str, body: dict[str, Any]) -> int:
    return (await client.post(path, json=body)).status_code


def test_empty_message_is_rejected_before_the_model(tmp_path: Path) -> None:
    # Act / Assert: пустая строка не должна доходить до провайдера (§6.1)
    assert with_client(tmp_path, lambda c: _post_status(c, "/api/message", {"text": "  "})) == 422


def test_events_stream_is_framed_and_ends(tmp_path: Path) -> None:
    """§10.1: кадр SSE — имя + id + JSON; поток конечен и отписывается."""
    # Arrange
    app, _ = make_app(tmp_path)

    # Act
    frames = run(_collect(app))

    # Assert: открывающий комментарий, потом два события, и подписчик снят
    assert frames[0] == ": ready\n\n"
    assert any("event: sentence" in frame for frame in frames)
    assert any("event: done" in frame for frame in frames)
    assert app.agent.bus._subscribers == []


async def _collect(app: WebApp) -> list[str]:
    """Пара кадров SSE: событие в шину — и читаем поток с лимитом (§14)."""

    async def poke() -> None:
        await asyncio.sleep(0)
        await app.agent.bus.emit("sentence", app.dialog, text="Из окна.")
        await app.agent.bus.emit("done", app.dialog, finish_reason="stop", sentences=1)

    task = asyncio.create_task(poke())
    frames = [chunk async for chunk in app.stream(limit=2)]
    await task
    return frames


def test_routes_match_the_transport_list(tmp_path: Path) -> None:
    """§10.1 плюс `POST /api/stop` — его в списке нет, но требует Esc (§9, ADR-0024)."""
    # Arrange
    app, _ = make_app(tmp_path)

    # Act
    paths = {route.path for route in create_app(app).routes}

    # Assert
    assert {
        "/",
        "/api/keys",
        "/api/sessions",
        "/api/message",
        "/api/decision",
        "/api/events",
        "/api/stop",
        "/api/summary",
        "/static",
    } <= paths


def test_summary_uses_the_i18n_phrase(tmp_path: Path) -> None:
    # Act
    app, _ = make_app(tmp_path)
    spoken = app.summary("trace")

    # Assert: пустая панель называется пустой (§8.2, §10.3 п. 6)
    assert spoken == translator(RU).t("speech.panel_empty", pane="Ход работы")


def test_summary_counts_steps_and_errors(tmp_path: Path) -> None:
    # Arrange: два шага и одна ошибка в истории (§6.3)
    app, _ = make_app(tmp_path)
    for ok in (True, False):
        app.sessions.append(
            app.dialog, "tool", "ok" if ok else "отказ", kind="tool_result", meta={"ok": ok}
        )
    app.sessions.append(app.dialog, "assistant", "", kind="tool_calls")

    # Act
    spoken = app.summary("trace")

    # Assert: числа словами до 20 (§8 п. 4)
    assert spoken == "Панель Ход работы. один шаг, одна ошибка"


# --- подтверждения (§7, §10.4) -----------------------------------------------


@pytest.mark.parametrize(
    ("answer", "expected"),
    [("1", "yes"), ("2", "no"), ("3", "explain"), ("", "no"), ("нет", "no"), ("да", "yes")],
)
def test_decision_words_map_like_line_mode(tmp_path: Path, answer: str, expected: str) -> None:
    # Arrange: кнопки 1/2/3 и те же слова, что в line-mode (§7)
    app, _ = make_app(tmp_path)
    app._approvals.put_nowait(answer)

    # Act / Assert
    assert app.approve(mock.Mock()) == expected


def test_approval_timeout_answers_no(tmp_path: Path) -> None:
    # Arrange: без ответа — отказ, а не зависший круг (§7)
    app, _ = make_app(tmp_path)
    app.approval_timeout_s = 0

    # Act / Assert
    assert app.approve(mock.Mock()) == "no"


def test_sse_frame_shape() -> None:
    # Arrange
    event = Event(
        seq=7,
        ts=utc_now(),
        session_id="s1",
        type="sentence",
        payload={"text": "Первое предложение."},
    )

    # Act
    frame = sse_frame(event)

    # Assert: имя типа + id + JSON (§3, §10.1)
    head, _, data = frame.partition("data: ")
    assert head.startswith("event: sentence\nid: 7\n")
    assert json.loads(data)["text"] == "Первое предложение."
    assert frame.endswith("\n\n")


# --- статус, выгрузка, новый диалог (§9, §6.3) --------------------------------


def test_status_reports_profile_model_and_state(tmp_path: Path) -> None:
    # Act
    data = with_client(tmp_path, lambda client: _json(client, "/api/status"))

    # Assert: баланс на этом тарифе недоступен — поле есть, но пустое (ADR-0025)
    required = {"profile", "model", "session", "state", "tokens", "balance", "spoken"}
    assert required <= set(data)
    assert data["balance"] is None
    assert "модель" in data["spoken"].lower() or "model" in data["spoken"].lower()


def test_export_route_serves_the_dialog_text(tmp_path: Path) -> None:
    # Arrange
    app, _ = make_app(tmp_path)
    app.sessions.append(app.dialog, "user", "проверка выгрузки")

    async def go() -> tuple[int, str, str]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(app)), base_url="http://t"
        ) as client:
            response = await client.get("/api/export", params={"fmt": "txt"})
            return (
                response.status_code,
                response.text,
                response.headers.get("content-disposition", ""),
            )

    # Act
    status, body, disposition = run(go())

    # Assert: тот же экспорт, что в CLI, и имя файла для сохранения (§6.3, шаг 9 П‑1)
    assert status == 200
    assert "проверка выгрузки" in body
    assert disposition.endswith(f'filename="chernysh-{app.dialog}.txt"')


def test_unknown_export_format_falls_back_to_markdown(tmp_path: Path) -> None:
    # Act
    app, _ = make_app(tmp_path)

    # Assert: «exe» не превращается в путь и не ломает ответ (§17.3)
    assert app.export("exe") == app.export("md")


def test_new_dialog_route_switches_the_current_one(tmp_path: Path) -> None:
    # Arrange
    app, _ = make_app(tmp_path)
    before = app.dialog

    async def go() -> str:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(app)), base_url="http://t"
        ) as client:
            return (await client.post("/api/sessions/new")).json()["current"]

    # Act
    after = run(go())

    # Assert
    assert after and after != before and app.dialog == after


def test_js_actions_exist_in_the_shared_keymap() -> None:
    """Браузер не имеет права выдумывать действие: только то, что есть в §9."""
    # Arrange
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    known = {item["action"] for item in keys_document(translator(RU))["actions"]}

    # Act: имена ключей блока `const actions = { … }`
    block = script.split("const actions = {", 1)[1].split("\n};", 1)[0]
    used = set(re.findall(r'^\s*"?([a-z][a-z-]*)"?\s*:', block, re.M))

    # Assert
    assert used, "блок действий пуст"
    assert used <= known, sorted(used - known)


# --- конфиг в разметке и целостность клиента (§10.3 п. 10, §17.7) --------------


def test_page_carries_theme_scale_and_language(tmp_path: Path) -> None:
    # Arrange: конфиг с явным масштабом и языком (§5)
    app, _ = make_app(tmp_path)
    app.settings = SimpleNamespace(  # type: ignore[assignment]
        ui=SimpleNamespace(locale="en", theme="system", font_scale=1.5)
    )

    # Act
    html = page_html(app)

    # Assert: три значения, которые сервер имеет право подставить (§10.3 п. 10)
    assert '<html lang="en" data-theme="system" style="--font-scale: 1.5">' in html


def test_page_defaults_to_high_contrast_and_russian(tmp_path: Path) -> None:
    # Arrange: конфиг отсутствует — окно не должно оставаться без темы
    app, _ = make_app(tmp_path)
    app.settings = None  # type: ignore[assignment]

    # Act / Assert
    assert '<html lang="ru" data-theme="high-contrast" style="--font-scale: 1">' in page_html(app)


def test_no_dead_buttons_in_the_page() -> None:
    """Кнопка без обработчика — это обещание, которое интерфейс не выполняет."""
    # Arrange
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    ids = set(re.findall(r'<button[^>]*id="([^"]+)"', html))

    # Act / Assert: кнопка подтверждения обрабатывается вместе (value + ловушка),
    # остальные — по идентификатору или через действие §9
    assert ids, "в странице нет кнопок"
    for ident in ids:
        assert ident in script or ident.startswith("approval-"), ident


def test_no_dangling_element_lookups() -> None:
    """`getElementById` обязан находить элемент: иначе клиент падает на старте."""
    # Arrange
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    script = (STATIC / "app.js").read_text(encoding="utf-8")

    # Act
    wanted = set(re.findall(r'getElementById\("([^"]+)"\)', script))

    # Assert
    missing = {name for name in wanted if f'id="{name}"' not in html}
    assert not missing, missing


def test_sessions_route_carries_the_current_history(tmp_path: Path) -> None:
    # Arrange: в диалоге уже есть реплика (§6.3)
    app, _ = make_app(tmp_path)
    app.sessions.append(app.dialog, "user", "что было раньше")

    async def go() -> dict[str, Any]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(app)), base_url="http://t"
        ) as client:
            return (await client.get("/api/sessions")).json()

    # Act
    data = run(go())

    # Assert: перезагрузка окна показывает историю (шаг 10 П‑1)
    assert [row["content"] for row in data["messages"]] == ["что было раньше"]


# --- F1, F2, F4, F8 в окне (§9, шаг 13 П‑1) -----------------------------------


def two_profile_app(tmp_path: Path) -> WebApp:
    """Окно на реальном реестре с двумя профилями: смена проверяется без сети."""
    conf = Settings(
        provider=cast(Any, {"active": "gigachat"}),
        providers={
            "gigachat": ProviderProfile(kind="gigachat", model="GigaChat-2"),
            "local": ProviderProfile(kind="openai", model="m", base_url="http://127.0.0.1:9/v1"),
        },
        ui=cast(Any, {"locale": "ru"}),
    )
    store = Sessions(tmp_path / "data.db")
    registry = ProviderRegistry(conf)
    agent = Agent(store, registry, tr=translator(RU))
    return WebApp(agent=agent, sessions=store, tr=translator(RU), settings=conf)


def test_providers_route_lists_and_switches(tmp_path: Path) -> None:
    # Arrange
    app = two_profile_app(tmp_path)

    async def go() -> tuple[dict[str, Any], dict[str, Any]]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(app)), base_url="http://t"
        ) as client:
            listed = (await client.get("/api/providers")).json()
            picked = (await client.post("/api/providers", json={"name": "local"})).json()
            return listed, picked

    # Act
    listed, picked = run(go())

    # Assert: имена и модели приходят, смена работает без перезапуска (§5, §13 шаг 13)
    assert [row["name"] for row in listed["providers"]] == ["gigachat", "local"]
    assert listed["active"] == "gigachat" and "GigaChat-2" in listed["spoken"]
    assert picked["active"] == "local" and app.agent.registry.active_name == "local"


def test_unknown_provider_is_a_spoken_refusal(tmp_path: Path) -> None:
    # Arrange
    app = two_profile_app(tmp_path)

    async def go() -> tuple[int, str]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(app)), base_url="http://t"
        ) as client:
            response = await client.post("/api/providers", json={"name": "нет-такого"})
            return response.status_code, response.json()["spoken"]

    # Act
    status, spoken = run(go())

    # Assert: отказ назван, активный профиль не изменён (§17.6)
    assert status == 404
    assert "нет в конфиге" in spoken
    assert app.agent.registry.active_name == "gigachat"


def test_help_route_returns_the_same_lines_as_the_cli(tmp_path: Path) -> None:
    # Arrange
    app = two_profile_app(tmp_path)

    # Act
    lines = _get_json(app, "/api/help")["lines"]

    # Assert: справка поверхности `web` — из единого источника §9
    assert lines == list(help_lines("web", translator(RU)))
    assert any("F6" in line for line in lines)


def test_verbosity_cycles_three_states(tmp_path: Path) -> None:
    # Arrange
    app = two_profile_app(tmp_path)
    app.verbosity = "normal"

    # Act
    first = _get_json(app, "/api/verbosity", method="post")
    second = _get_json(app, "/api/verbosity", method="post")
    third = _get_json(app, "/api/verbosity", method="post")

    # Assert: normal → detailed → brief → normal, фраза с сервера (§17.5)
    assert [first["mode"], second["mode"], third["mode"]] == ["detailed", "brief", "normal"]
    assert first["spoken"].startswith("Подробности речи:")


async def _get_json_body(client: httpx.AsyncClient, path: str, method: str) -> dict[str, Any]:
    response = await getattr(client, method)(path)
    return response.json()


def _get_json(app: WebApp, path: str, *, method: str = "get") -> dict[str, Any]:
    async def go() -> dict[str, Any]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(app)), base_url="http://t"
        ) as client:
            return await _get_json_body(client, path, method)

    return run(go())
