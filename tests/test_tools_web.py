"""`web_fetch` (ТЗ §7): SSRF-граница, «только текст», 200 КБ и подтверждение по домену.

Сеть в тестах не нужна: граница проверяется подменённым резолвером, а ответы
даёт :class:`httpx.MockTransport` (§14). Отдельно проверяется то, ради чего
инструмент и вынесен в свой модуль (§19, п. 25): локальные имена, приватные
адреса, редирект внутрь сети и честный счётчик обрезки.
"""

from __future__ import annotations

import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from chernysh.core.events import EventBus
from chernysh.core.provider import ToolCall
from chernysh.core.tools import Tool, ToolContext, ToolError, default_tools, web_tools
from chernysh.core.tools.runtime import ToolRuntime
from chernysh.core.tools.webfetch import (
    WEB_FETCH,
    WEB_MAX_BYTES,
    WEB_MAX_REDIRECTS,
    Guard,
    html_to_text,
)
from chernysh.i18n import Translator, translator
from tests.helpers import run

PUBLIC_IP = "93.184.216.34"

Handler = Callable[[httpx.Request], httpx.Response]


def context(tmp_path: Path, tr: Translator) -> ToolContext:
    return ToolContext(sandbox=tmp_path, tr=tr)


def make_web(
    tr: Translator,
    tmp_path: Path,
    handler: Handler,
    *,
    resolver: Callable[[str], list[str]] | None = None,
) -> tuple[Tool, list[str]]:
    """Инструмент над подставным сервером; вторым значением — куда реально ходили."""
    seen: list[str] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return handler(request)

    made = web_tools(
        tr,
        transport=httpx.MockTransport(record),
        resolver=resolver or (lambda host: [PUBLIC_IP]),
    )[0]
    return made, seen


def page(body: bytes, ctype: str = "text/html; charset=utf-8", **headers: str) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": ctype, **headers}, content=body)


def runtime(
    tool: Tool,
    tr: Translator,
    tmp_path: Path,
    *,
    answer: Any = "да",
    bus: EventBus | None = None,
) -> ToolRuntime:
    return ToolRuntime(
        [tool],
        context(tmp_path, tr),
        bus=bus or EventBus(),
        approver=lambda request: answer,
        approve_mode="always",
    )


# --- граница (§7: запрет localhost и private IP) ---------------------------------


@pytest.mark.parametrize(
    ("url", "phrase"),
    [
        ("http://localhost/x", "Локальные адреса закрыты: localhost"),
        ("https://app.internal/login", "Локальные адреса закрыты: app.internal"),
        ("http://127.0.0.1:8080/", "Закрытые сети недоступны: 127.0.0.1"),
        ("http://10.1.2.3/", "Закрытые сети недоступны: 10.1.2.3"),
        ("https://192.168.0.1/admin", "Закрытые сети недоступны: 192.168.0.1"),
        ("http://169.254.169.254/latest/meta-data", "Закрытые сети недоступны: 169.254.169.254"),
        ("http://[::1]/", "Закрытые сети недоступны: ::1"),
        ("http://[fd00::5]/", "Закрытые сети недоступны: fd00::5"),
        ("file:///etc/passwd", "Открывать можно только ссылки http и https"),
        ("ftp://example.com/pub", "Открывать можно только ссылки http и https"),
        ("example.com/page", "Открывать можно только ссылки http и https"),
        ("https://user:secret@example.com/", "Логин и пароль в адресе запрещены: example.com"),
        ("https://example.com:99999/", "Неверный порт в адресе: example.com"),
        ("   ", "Адрес страницы не указан"),
    ],
    ids=[
        "localhost",
        "internal",
        "loopback-port",
        "private-10",
        "private-192",
        "metadata",
        "ipv6-loopback",
        "ipv6-ula",
        "file",
        "ftp",
        "no-scheme",
        "userinfo",
        "bad-port",
        "empty",
    ],
)
def test_blocked_address_is_refused_before_any_request(
    url: str, phrase: str, tr: Translator, tmp_path: Path
) -> None:
    # Arrange
    made, seen = make_web(tr, tmp_path, lambda request: page("нет".encode()))

    # Act / Assert: отказа достаточно, чтобы до сети не дошло
    with pytest.raises(ToolError) as caught:
        made.run({"url": url}, context(tmp_path, tr))
    assert caught.value.code == "validation"
    assert caught.value.speak(tr) == phrase
    assert seen == []


def test_domain_resolving_into_private_net_is_refused(tr: Translator, tmp_path: Path) -> None:
    # Arrange: имя публичное, а ответ DNS отдаёт внутреннюю машину
    made, seen = make_web(
        tr, tmp_path, lambda request: page(b"x"), resolver=lambda host: [PUBLIC_IP, "10.0.0.7"]
    )

    # Act / Assert
    with pytest.raises(ToolError) as caught:
        made.run({"url": "https://example.com/"}, context(tmp_path, tr))
    assert caught.value.key == "tool.web.private"
    assert seen == []


def test_unresolved_name_is_a_network_refusal(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    def broken(host: str) -> list[str]:
        raise socket.gaierror("no such name")

    made, _ = make_web(tr, tmp_path, lambda request: page(b"x"), resolver=broken)

    # Act / Assert
    with pytest.raises(ToolError) as caught:
        made.run({"url": "https://nowhere.example/"}, context(tmp_path, tr))
    assert caught.value.code == "network"
    assert caught.value.speak(tr) == "Не могу найти адрес сайта: nowhere.example"


def test_target_keeps_query_but_drops_fragment_and_login(tr: Translator) -> None:
    # Arrange
    guard = Guard(tr, resolver=lambda host: [PUBLIC_IP])

    # Act
    target = guard.target("https://Example.COM:443/docs/a?b=1#secret")

    # Assert: в историю и в речь уходит ровно подтверждённый адрес (§7)
    assert target.url == "https://example.com/docs/a?b=1"
    assert (target.host, target.port, target.scheme) == ("example.com", 443, "https")


def test_ipv6_port_is_kept_in_the_address(tr: Translator) -> None:
    # Arrange
    guard = Guard(tr, resolver=lambda host: ["2606:4700:4700::1111"])

    # Act
    target = guard.target("http://[2606:4700:4700::1111]:8080/x")

    # Assert: без скобок httpx адрес не принял бы
    assert target.url == "http://[2606:4700:4700::1111]:8080/x"


# --- что отдаём модели (§7: 200 КБ, только текст) ---------------------------------


def test_html_is_reduced_to_text(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    body = (
        "<html><head><title>Привет</title><style>body{color:red}</style></head><body>"
        "<h1>Заголовок</h1><p>первая   строка&nbsp;с NBSP</p><script>alert(1)</script>"
        "<p>вторая</p></body></html>"
    ).encode()
    made, seen = make_web(tr, tmp_path, lambda request: page(body))

    # Act
    result = made.run({"url": "https://example.com/"}, context(tmp_path, tr))

    # Assert: заголовок страницы остался, разметка, стили и скрипты — нет
    assert result.output.splitlines() == [
        "Привет",
        "Заголовок",
        "",
        "первая строка с NBSP",
        "",
        "вторая",
    ]
    assert result.summary == f"Прочитано {len(body)} байт с example.com"
    assert seen == ["https://example.com/"]


def test_plain_text_is_returned_as_is(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    made, _ = make_web(tr, tmp_path, lambda request: page("привет\nмир\n".encode(), "text/plain"))

    # Act
    result = made.run({"url": "https://example.com/a.txt"}, context(tmp_path, tr))

    # Assert
    assert result.output == "привет\nмир"


def test_non_text_type_is_refused(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    made, _ = make_web(tr, tmp_path, lambda request: page(b"\x89PNG", "image/png"))

    # Act / Assert (§7: «только текст»)
    with pytest.raises(ToolError) as caught:
        made.run({"url": "https://example.com/cat.png"}, context(tmp_path, tr))
    assert caught.value.code == "binary"
    assert caught.value.speak(tr) == "Это не текст: image/png"


def test_binary_bytes_under_a_text_type_are_refused(tr: Translator, tmp_path: Path) -> None:
    # Arrange: сервер врал про content-type
    made, _ = make_web(tr, tmp_path, lambda request: page(b"\x00\x01\x02\x03" * 40, "text/plain"))

    # Act / Assert
    with pytest.raises(ToolError) as caught:
        made.run({"url": "https://example.com/bin"}, context(tmp_path, tr))
    assert caught.value.speak(tr) == "Это не текст"


def test_page_is_cut_at_the_limit(tr: Translator, tmp_path: Path) -> None:
    # Arrange: страница вдвое больше лимита §7
    body = b"a" * (WEB_MAX_BYTES * 2)
    made, _ = make_web(tr, tmp_path, lambda request: page(body, "text/plain"))

    # Act
    result = made.run({"url": "https://example.com/big"}, context(tmp_path, tr))

    # Assert: обрезка названа и в сводке, и в тексте для модели
    note = "\n\nСтраница обрезана по лимиту 204800 байт"
    assert len(result.output) == WEB_MAX_BYTES + len(note)
    assert result.output.endswith(note)
    assert result.summary == f"Прочитано {WEB_MAX_BYTES} байт с example.com, страница обрезана"
    assert result.clip.dropped_bytes == WEB_MAX_BYTES
    assert result.ok


@pytest.mark.parametrize(("status", "code"), [(404, "not_found"), (503, "network")])
def test_error_status_becomes_a_spoken_refusal(
    status: int, code: str, tr: Translator, tmp_path: Path
) -> None:
    # Arrange
    made, _ = make_web(tr, tmp_path, lambda request: httpx.Response(status, text="нет"))

    # Act / Assert
    with pytest.raises(ToolError) as caught:
        made.run({"url": "https://example.com/x"}, context(tmp_path, tr))
    assert caught.value.code == code
    assert caught.value.speak(tr) == f"Страница не открылась, код {status}"


def test_empty_page_is_not_an_error(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    made, _ = make_web(tr, tmp_path, lambda request: page(b"<div></div>"))

    # Act
    result = made.run({"url": "https://example.com/"}, context(tmp_path, tr))

    # Assert: пустая страница — исход, а не падение; модель получит «пусто»
    assert result.ok
    assert result.output == ""
    assert result.summary == "example.com: в странице нет текста"


# --- редиректы (ADR-0016: граница на каждом переходе) -----------------------------


def test_public_redirect_is_followed(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(302, headers={"location": "/new"})
        return page("новое".encode(), "text/plain")

    made, seen = make_web(tr, tmp_path, handler)

    # Act
    result = made.run({"url": "https://example.com/old"}, context(tmp_path, tr))

    # Assert: относительный `Location` разобран от текущего адреса
    assert result.output == "новое"
    assert seen == ["https://example.com/old", "https://example.com/new"]


def test_redirect_into_the_local_network_is_refused(tr: Translator, tmp_path: Path) -> None:
    # Arrange: публичный сервер отправляет нас в metadata-адрес
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(301, headers={"location": "http://169.254.169.254/latest/meta/"})

    made, seen = make_web(tr, tmp_path, handler)

    # Act / Assert: второй запрос не сделан — граница сработала до соединения
    with pytest.raises(ToolError) as caught:
        made.run({"url": "https://example.com/step"}, context(tmp_path, tr))
    assert caught.value.key == "tool.web.private"
    assert seen == ["https://example.com/step"]


def test_redirect_loop_is_stopped(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    counter = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        counter["n"] += 1
        return httpx.Response(302, headers={"location": f"/round{counter['n']}"})

    made, seen = make_web(tr, tmp_path, handler)

    # Act / Assert: не больше трёх переходов (§7, ADR-0016)
    with pytest.raises(ToolError) as caught:
        made.run({"url": "https://example.com/"}, context(tmp_path, tr))
    assert caught.value.speak(tr) == "Слишком много перенаправлений: example.com"
    assert len(seen) == WEB_MAX_REDIRECTS + 1


# --- подтверждения (§7: первый домен) --------------------------------------------


def test_spec_matches_the_policy_table(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    made, _ = make_web(tr, tmp_path, lambda request: page(b"x"))

    # Assert
    assert made.name == WEB_FETCH
    assert made.spec.confirm == "new_domain"
    assert made.spec.max_bytes == 200 * 1024
    assert made.spec.parameters["required"] == ["url"]


def test_preview_asks_about_the_domain_not_the_url(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    made, _ = make_web(tr, tmp_path, lambda request: page(b"x"))

    # Act
    draft = made.preview({"url": "https://docs.example.com/a?k=1#x"}, context(tmp_path, tr))

    # Assert: remember — домен, его запоминает рантайм после «да» (§7)
    assert draft.kind == "web"
    assert draft.title == "Открыть docs.example.com"
    assert draft.detail == "только текст, до 200 КБ"
    assert draft.remember == "docs.example.com"


def test_approval_phrase_matches_the_golden_shape(tr: Translator, tmp_path: Path) -> None:
    """§8.2: «Требуется подтверждение. {title}: {detail}. Да, нет или объясни.»"""
    # Arrange
    made, _ = make_web(tr, tmp_path, lambda request: page(b"x"))
    draft = made.preview({"url": "https://example.com/"}, context(tmp_path, tr))

    # Act
    spoken = tr.t("speech.approval", title=draft.title, detail=draft.detail)

    # Assert
    assert spoken == (
        "Требуется подтверждение. Открыть example.com: только текст, до 200 КБ. "
        "Да, нет или объясни."
    )


def test_blocked_host_is_refused_without_asking(tr: Translator, tmp_path: Path) -> None:
    # Arrange: подтверждение не должно предлагать открыть 127.0.0.1
    asked: list[str] = []

    def approver(request: Any) -> str:
        asked.append(request.title)
        return "да"

    made, _ = make_web(tr, tmp_path, lambda request: page(b"x"))
    rt = ToolRuntime(
        [made], context(tmp_path, tr), bus=EventBus(), approver=approver, approve_mode="always"
    )

    # Act
    outcome = run(
        rt.execute([ToolCall(id="c1", name=WEB_FETCH, arguments={"url": "http://127.0.0.1/"})])
    )[0]

    # Assert
    assert outcome.result.code == "validation"
    assert asked == []


def test_second_page_on_the_same_domain_does_not_ask(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    asked: list[str] = []

    def approver(request: Any) -> str:
        asked.append(request.title)
        return "да"

    made, _ = make_web(tr, tmp_path, lambda request: page(b"ok", "text/plain"))
    rt = ToolRuntime(
        [made], context(tmp_path, tr), bus=EventBus(), approver=approver, approve_mode="always"
    )

    # Act: тот же домен, тот же домен с портом, потом другой
    for index, url in enumerate(
        (
            "https://example.com/a",
            "https://example.com/b",
            "https://example.com:8443/c",
            "http://other.example/",
        )
    ):
        run(rt.execute([ToolCall(id=f"c{index}", name=WEB_FETCH, arguments={"url": url})]))

    # Assert: спросили один раз на домен — «при первом домене» (§7)
    assert asked == ["Открыть example.com", "Открыть other.example"]
    assert rt.domains == {"example.com", "other.example"}


def test_refusal_does_not_touch_the_network(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    made, seen = make_web(tr, tmp_path, lambda request: page(b"x"))

    # Act
    outcome = run(
        runtime(made, tr, tmp_path, answer="нет").execute(
            [ToolCall(id="c1", name=WEB_FETCH, arguments={"url": "https://example.com/"})]
        )
    )[0]

    # Assert
    assert outcome.result.code == "denied"
    assert seen == []


def test_events_are_the_same_shape_as_other_tools(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    bus = EventBus()
    made, _ = make_web(tr, tmp_path, lambda request: page(b"ok", "text/plain"))

    # Act
    call = ToolCall(id="c9", name=WEB_FETCH, arguments={"url": "https://example.com/"})
    run(runtime(made, tr, tmp_path, bus=bus).execute([call]))

    # Assert (§3): вызов → вопрос → ответ пользователя → итог
    assert bus.types() == ["tool_call", "approval_request", "approval_result", "tool_result"]
    assert [p["kind"] for p in payloads(bus, "approval_request")] == ["web"]
    assert payloads(bus, "tool_result")[0]["ok"] is True


def payloads(bus: EventBus, type_: str) -> list[dict[str, Any]]:
    return [event.payload for event in bus.history() if event.type == type_]


# --- речь и реестр ---------------------------------------------------------------


def test_every_default_tool_has_a_spoken_name(tr: Translator) -> None:
    """`Announcer` ищет фразу по `tool.<имя>`: ключ `tool.webfetch` не подходил.

    Проверка на всём реестре — чтобы новый инструмент не озвучивался сырым именем.
    """
    for item in default_tools(tr):
        assert tr.has(f"tool.{item.name}"), item.name


def test_default_tools_lists_seven_names(tr: Translator) -> None:
    # Act / Assert: шесть файловых и командных плюс `web_fetch` (§7)
    assert [item.name for item in default_tools(tr)] == [
        "list_dir",
        "read_file",
        "write_file",
        "edit_file",
        "search",
        "run_shell",
        WEB_FETCH,
    ]


def test_html_to_text_collapses_blank_lines_and_unescapes() -> None:
    # Act
    text = html_to_text("<ul><li>раз</li><li>два</li></ul>&amp; конец")

    # Assert
    assert text == "раз\n\nдва\n\n& конец"


def test_web_phrase_lets_the_backend_read_an_address() -> None:
    """Английская фраза о странице — без кириллицы и без «%20» внутри речи (§17.5)."""
    en = translator("en")
    phrase = en.t("tool.web_fetch", url="https://site.example/a")
    assert phrase == "Opening page https://site.example/a."
    assert en.t("tool.web.detail", size=200) == "text only, up to 200 KB"
