"""Живая проверка окна: axe-core, клавиатура и политики живых регионов (ТЗ §14).

Здесь единственный тест в репозитории, который поднимает настоящий браузер. Он
помечен `browser` и пропускается, если браузера нет: обычный прогон (§14) обязан
работать без загрузки Chromium, иначе он падает на первой же машине без сети.

Поднимаются: сервер приложения на свободном порту в фоновом потоке и Chrome/Edge
каналами системы (`channel=`), чтобы не тянуть свой браузер. Проверяется то, что
статическими тестами не проверяется: дерево доступности, реакция на `F6`/`Alt+…`,
и что `axe-core` не находит critical/serious.
"""

from __future__ import annotations

import re
import socket
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.browser

from chernysh.core.agent import Agent  # noqa: E402
from chernysh.core.provider import Delta, Finish  # noqa: E402
from chernysh.core.session import Sessions  # noqa: E402
from chernysh.frontends.web import WebApp, create_app  # noqa: E402
from chernysh.i18n import translator  # noqa: E402
from tests.test_agent import StubProvider, _StubRegistry  # noqa: E402


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def server(tmp_path_factory: Any) -> Iterator[str]:
    """Настоящий uvicorn на свободном порту: браузеру нужен реальный сокет."""
    import uvicorn

    root = tmp_path_factory.mktemp("web-browser")
    store = Sessions(root / "data.db")
    provider = StubProvider([Delta(text="Ответ в окне."), Finish()])
    agent = Agent(store, _StubRegistry(provider), tr=translator("ru"))  # type: ignore[arg-type]
    app = WebApp(agent=agent, sessions=store, tr=translator("ru"), session_id=store.create("тест"))
    port = _free_port()
    config = uvicorn.Config(create_app(app), host="127.0.0.1", port=port, log_level="error")
    service = uvicorn.Server(config)
    thread = threading.Thread(target=service.run, daemon=True)
    thread.start()
    for _ in range(100):
        if service.started:
            break
        threading.Event().wait(0.05)
    yield f"http://127.0.0.1:{port}/"
    service.should_exit = True
    thread.join(timeout=5)
    store.close()


@pytest.fixture(scope="module")
def browser_channel() -> str:
    """Системный Chrome или Edge — без скачивания браузера (§17.2)."""
    from playwright.sync_api import sync_playwright

    candidates = ("chrome", "msedge", "chromium")
    with sync_playwright() as playwright:
        for name in candidates:
            try:
                browser = playwright.chromium.launch(channel=name, headless=True)
            except Exception:  # noqa: BLE001, S112 - следующий канал, логировать нечего
                continue
            browser.close()
            return name
    pytest.skip("нет установленного браузера для проверки axe (§14)")


def _open(server: str, channel: str) -> tuple[Any, Any]:
    from playwright.sync_api import sync_playwright

    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(channel=channel, headless=True)
    page = browser.new_page()
    page.goto(server, wait_until="networkidle")
    return playwright, page


def test_page_renders_and_matches_the_skeleton(server: str, browser_channel: str) -> None:
    # Arrange
    playwright, page = _open(server, browser_channel)
    try:
        # Act / Assert: страницы нет без `lang`, а поля ввода должен находить скринридер
        assert page.locator("html").get_attribute("lang") == "ru"
        assert page.locator("#prompt").count() == 1
        assert page.locator("#announcer").get_attribute("aria-live") == "polite"
        assert page.locator("#alerts").get_attribute("aria-live") == "assertive"
    finally:
        page.close()
        playwright.stop()


def test_exactly_one_live_content_region(server: str, browser_channel: str) -> None:
    """§10.3 п. 1: панелей с `aria-live=polite` — не больше одной."""
    playwright, page = _open(server, browser_channel)
    try:
        polite = page.eval_on_selector_all(
            '[aria-live="polite"]', "els => els.map(e => e.id || e.tagName)"
        )
        assert polite.count("answer") + polite.count("trace") + polite.count("messages") <= 1, (
            polite
        )
        assert "announcer" in polite  # служебный регион (§10.3 п. 2)
    finally:
        page.close()
        playwright.stop()


def test_keyboard_moves_focus_between_panels(server: str, browser_channel: str) -> None:
    """§14: `F6`/`Alt+…` переводят фокус — это же шаг 5 П‑1."""
    playwright, page = _open(server, browser_channel)
    try:
        page.focus("#prompt")
        page.keyboard.press("F6")
        first = page.evaluate("document.activeElement.id")
        page.keyboard.press("Alt+3")
        trace = page.evaluate("document.activeElement.id")
        assert first != "prompt", first
        assert trace == "trace", trace
    finally:
        page.close()
        playwright.stop()


def test_axe_reports_no_critical_or_serious(server: str, browser_channel: str) -> None:
    """§14: axe-core — 0 critical и 0 serious."""
    from axe_playwright_python.sync_playwright import Axe

    playwright, page = _open(server, browser_channel)
    try:
        results = Axe().run(page)
        violations = results.response.get("violations", [])
        bad = [
            f"{item['impact']}: {item['id']} — {item['help']} :: "
            + "; ".join(
                f"{node.get('target')} {node.get('failureSummary', '')[:160]}".replace("\n", " ")
                for node in item.get("nodes", [])[:3]
            )
            for item in violations
            if item.get("impact") in {"critical", "serious"}
        ]
        assert not bad, bad
    finally:
        page.close()
        playwright.stop()


def test_every_mapped_key_has_a_handler() -> None:
    """Каждая клавиша §9 обязана что-то делать в окне — иначе карта врёт.

    Обратная проверка к тесту из `test_web_server.py` (там — что клиент не
    выдумывает действий). Разрыв допустим ровно один и только явный: палитра
    `Ctrl+P` ещё не сделана, она в плане Ф3 следующим шагом.
    """
    # Arrange
    script = Path("src/chernysh/frontends/web/static/app.js").read_text(encoding="utf-8")
    block = script.split("const actions = {", 1)[1].split("\n};", 1)[0]
    handled = set(re.findall(r'^\s*"?([a-z][a-z-]+)"?\s*:', block, re.M))
    from chernysh.frontends.web import keys_document
    from chernysh.i18n import translator

    mapped = {item["action"] for item in keys_document(translator("ru"))["actions"]}
    pending = {"palette"}

    # Act / Assert
    assert mapped - handled == pending, sorted(mapped - handled)
