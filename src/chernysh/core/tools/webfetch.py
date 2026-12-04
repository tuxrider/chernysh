"""`web_fetch` (ТЗ §7): страница как текст, с SSRF-границей и подтверждением по домену.

Седьмой инструмент §7 сделан последним шагом Ф2 именно из-за границы (§19, п. 25):
он единственный выходит в сеть мимо провайдера, и «запрет localhost и приватных
сетей» здесь не опция, а условие допуска. Проверка живёт в :class:`Guard` —
отдельно от песочницы: файловые пути и адреса сетят по-разному, и тащить адресные
списки в ``resolve_in_sandbox`` значило бы смешивать две угрозы (ADR-0016).

Что происходит на вызов:

* адрес разбирается сам, ``fragment`` и логин с паролем выбрасываются — в историю
  и в речь не попадает то, что пользователь не подтверждал (§7);
* схема только `http`/`https`, хост не из локальных имён, DNS не даёт непубличного
  адреса (§7: «запрет localhost/private IP»);
* каждый переход проверяется заново: «публичный» сервер, перенаправляющий на
  `127.0.0.1`, остаётся отказом, а не разрешением;
* принято не больше 200 КБ и только текстовый тип; HTML сворачивается в текст
  стандартным :mod:`html.parser` — новой зависимости ради этого нет (§17.2).

Ограничение, которое надо знать: между проверкой адреса и соединением имя может
резолвиться иначе (DNS rebinding). Полное закрытие требует пиннинга IP в своём
транспорте; решение и риск зафиксированы в ADR-0016.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from ... import __version__
from ...i18n import Translator
from .base import (
    KIB,
    ApprovalDraft,
    Clip,
    Tool,
    ToolContext,
    ToolError,
    ToolResult,
    ToolSpec,
    arg_str,
    looks_binary,
)

#: имя инструмента §7 — его видит модель
WEB_FETCH = "web_fetch"
#: лимит тела §7 — 200 КБ
WEB_MAX_BYTES = 200 * KIB
#: таймаут одного вызова (§5 `agent.tool_timeout_s` может его заменить)
WEB_TIMEOUT_S = 30
#: сколько переходов принимаем, прежде чем решить, что нас водят по кругу
WEB_MAX_REDIRECTS = 3
#: сколько байтов смотрим на признак «это не текст»
SNIFF_BYTES = 1024
#: схемы, которым доверяем (§7)
ALLOWED_SCHEMES = frozenset({"http", "https"})
#: имена, которые указывают на эту машину или на служебные сети (§7)
BLOCKED_HOSTS = frozenset(
    {
        "localhost",
        "localdomain",
        "metadata",
        "metadata.google.internal",
        "instance-data",
    }
)
#: доменные суффиксы локальных имён: их не стоит и резолвить
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".test", ".onion")
#: коды, после которых идём по `Location`, а не отдаём страницу
REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
#: типы, которые имеют смысл как текст для модели (§7: «только текст»)
TEXT_TYPES = frozenset(
    {
        "application/json",
        "application/xml",
        "application/xhtml+xml",
        "application/rss+xml",
        "application/atom+xml",
        "application/problem+json",
        "application/javascript",
        "application/x-javascript",
        "text/plain",
        "text/html",
    }
)
#: чем заканчивается имя типа, чтобы считать его текстом (`image/svg+xml` — исключение)
TEXT_SUFFIXES = ("+json", "+xml")
#: что выкидывается из HTML целиком, включая содержимое
SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg"})
#: теги, которые дают границу строки — иначе весь текст слипается в одну простыню
BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "br",
        "li",
        "tr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "section",
        "article",
        "header",
        "footer",
        "table",
        "ul",
        "ol",
        "dt",
        "dd",
        "pre",
        "blockquote",
        "hr",
    }
)

#: заголовки запроса: просим текст, представляемся приложением (§18: видно, кто ходил)
WEB_HEADERS: dict[str, str] = {
    "User-Agent": f"chernysh/{__version__}",
    "Accept": "text/html,application/xhtml+xml,text/plain,application/json;q=0.8,*/*;q=0.1",
}

#: чем подменяют резолвинг в тестах и в `doctor` (§14: сеть не нужна тесту)
Resolver = Callable[[str], list[str]]


def resolve_host(host: str) -> list[str]:
    """Адреса хоста по имени (семейства TCP). ``gaierror`` поднимает вызывающий.

    Raises:
        OSError: имя не найдено — :class:`Guard` переводит его в ``network``.
    """
    return [str(info[4][0]) for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]


def _trim(text: str) -> str:
    """Короткий вид адреса для фразы: весь URL в речь не идёт (§8)."""
    return text.strip()[:80]


@dataclass(slots=True, frozen=True)
class Target:
    """Адрес, прошедший границу §7: без логина, без ``fragment``.

    Attributes:
        url: каноническая форма для запроса (путь ``""`` превращается в ``/``).
        host: хост в нижнем регистре — он же ключ подтверждения (§7).
        scheme: ``http`` или ``https``.
        port: порт (подставленный по схеме, если модель его не указала).
    """

    url: str
    host: str
    scheme: str
    port: int


@dataclass(slots=True, frozen=True)
class _Page:
    """Что осталось от ответа: текст и честный счётчик отброшенного."""

    text: str
    kept: int
    dropped: int
    truncated: bool


class Guard:
    """SSRF-граница `web_fetch` (§7): схема, хост, адреса, порт.

    Args:
        tr: переводчик фраз отказа (§17.5).
        resolver: чем узнавать адреса; в тестах подставляется, чтобы проверка
            работала без сети и без DNS (§14).
    """

    def __init__(self, tr: Translator, resolver: Resolver | None = None) -> None:
        self.tr = tr
        self.resolver = resolver or resolve_host

    def target(self, raw: str) -> Target:
        """Разобрать адрес и проверить его до всякого соединения.

        Args:
            raw: строка `url` из аргументов модели.

        Returns:
            :class:`Target` — адрес, к которому можно идти.

        Raises:
            ToolError: ``validation`` — схема, хост, порт или адрес приватный;
                ``not_found``/``network`` — имя не резолвится.
        """
        text = (raw or "").strip()
        if not text:
            raise ToolError("validation", key="tool.web.empty")
        parts = urlsplit(text)
        scheme = parts.scheme.lower()
        if scheme not in ALLOWED_SCHEMES:
            raise ToolError("validation", key="tool.web.scheme")
        host = (parts.hostname or "").rstrip(".").lower()
        if not host:
            raise ToolError("validation", key="tool.web.host", params={"host": _trim(text)})
        try:
            port = parts.port
        except ValueError as err:  # порт не число — адрес невалиден
            raise ToolError("validation", key="tool.web.port", params={"host": host}) from err
        if parts.username or parts.password:
            raise ToolError("validation", key="tool.web.credentials", params={"host": host})
        default = 443 if scheme == "https" else 80
        port = port or default
        if not 0 < port <= 65535:
            raise ToolError("validation", key="tool.web.host", params={"host": host})
        self._check_host(host)
        # IPv6-литерал без скобок httpx не примет, а порт по схеме можно не писать
        named = f"[{host}]" if ":" in host else host
        netloc = named if port == default else f"{named}:{port}"
        return Target(
            url=urlunsplit((scheme, netloc, parts.path or "/", parts.query, "")),
            host=host,
            scheme=scheme,
            port=port,
        )

    def _check_host(self, host: str) -> None:
        """Локальное имя и приватные адреса — отказ (§7: «запрет localhost/private IP»)."""
        if host in BLOCKED_HOSTS or host.endswith(BLOCKED_SUFFIXES):
            raise ToolError("validation", key="tool.web.local", params={"host": host})
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            ips = self._addresses(host)
        else:
            # IPv6 в скобках: `hostname` уже вернул чистый адрес
            ips = [str(literal)]
        blocked = [ip for ip in ips if not _is_public(ip)]
        if blocked:
            raise ToolError("validation", key="tool.web.private", params={"host": host})

    def _addresses(self, host: str) -> list[str]:
        try:
            found = [ip for ip in self.resolver(host) if ip]
        except OSError as err:
            raise ToolError(
                "network", key="tool.web.resolve", params={"host": host}, message=str(err)
            ) from err
        if not found:
            raise ToolError("not_found", key="tool.web.resolve", params={"host": host})
        return found


def web_tools(
    tr: Translator,
    *,
    transport: httpx.BaseTransport | None = None,
    resolver: Resolver | None = None,
    default_timeout: int = WEB_TIMEOUT_S,
) -> list[Tool]:
    """Один инструмент `web_fetch`; подтверждение — при первом домене (§7).

    Args:
        tr: переводчик описания для модели и фраз отказа (§17.5).
        transport: транспорт httpx; ``None`` — обычная сеть, в тестах —
            :class:`httpx.MockTransport` (§14).
        resolver: подмена DNS для проверки границы.
        default_timeout: секунд на вызов, если в конфиге таймаут не задан.

    Returns:
        Список для :func:`chernysh.core.tools.default_tools`.
    """
    guard = Guard(tr, resolver)
    return [
        Tool(
            spec=ToolSpec(
                name=WEB_FETCH,
                description=tr.t("tool.web.desc"),
                parameters={
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": tr.t("tool.web.arg.url")},
                    },
                    "required": ["url"],
                },
                # §7: спрашиваем один раз на домен; ответ помнит `ToolRuntime.domains`
                confirm="new_domain",
                timeout_s=default_timeout,
                max_bytes=WEB_MAX_BYTES,
            ),
            handler=lambda args, ctx: _fetch(args, ctx, guard, tr, transport, default_timeout),
            preview=lambda args, ctx: _preview(args, guard, tr),
        )
    ]


def _preview(args: dict[str, Any], guard: Guard, tr: Translator) -> ApprovalDraft:
    """Черновик подтверждения: домен и лимит — спрашивать один раз на домен (§7).

    Граница проверяется **до** вопроса: `http://127.0.0.1` не должен превращаться
    в приглашение «Открыть 127.0.0.1», отказ на него звучит сразу (§19, п. 25).
    """
    target = guard.target(arg_str(args, "url"))
    return ApprovalDraft(
        kind="web",
        title=tr.t("tool.title.web", host=target.host),
        detail=tr.t("tool.web.detail", size=WEB_MAX_BYTES // KIB),
        lines=(target.url,),
        remember=target.host,
        args={"url": target.url},
    )


def _fetch(
    args: dict[str, Any],
    ctx: ToolContext,
    guard: Guard,
    tr: Translator,
    transport: httpx.BaseTransport | None,
    default_timeout: int,
) -> ToolResult:
    """Открыть страницу и вернуть текст для модели (§7)."""
    target = guard.target(arg_str(args, "url"))
    started = ctx.clock()
    page = _open(
        target,
        guard,
        tr,
        timeout=ctx.timeout_s or default_timeout,
        transport=transport,
    )
    elapsed = ctx.elapsed_ms(started)
    if not page.text.strip():
        summary = tr.t("tool.web.blank", host=target.host)
        return ToolResult(ok=True, output="", summary=summary, elapsed_ms=elapsed, detail=summary)
    body = page.text
    if page.truncated:
        body = f"{body}\n\n{tr.t('tool.web.cut_note', size=WEB_MAX_BYTES)}"
    summary = tr.t(
        "tool.web.cut" if page.truncated else "tool.web.summary",
        host=target.host,
        size=page.kept,
    )
    return ToolResult(
        ok=True,
        output=body,
        summary=summary,
        elapsed_ms=elapsed,
        clip=Clip(text=body, dropped_bytes=page.dropped),
        detail=summary,
    )


def _open(
    target: Target,
    guard: Guard,
    tr: Translator,
    *,
    timeout: int,
    transport: httpx.BaseTransport | None,
) -> _Page:
    """Сходить за страницей, проверяя каждый переход (§7, ADR-0016).

    Редиректы идут вручную: ``follow_redirects=True`` проверил бы только первый
    адрес, а именно на переходе в `169.254.169.254` граница и нужна.
    """
    url = target.url
    try:
        with httpx.Client(
            transport=transport,
            timeout=timeout,
            follow_redirects=False,
        ) as client:
            for _ in range(WEB_MAX_REDIRECTS + 1):
                try:
                    with client.stream("GET", url, headers=WEB_HEADERS) as response:
                        location = response.headers.get("location", "")
                        if response.status_code in REDIRECT_CODES and location:
                            url = guard.target(str(response.url.join(location))).url
                            continue
                        return _page(response, tr)
                except httpx.TimeoutException as err:
                    raise ToolError(
                        "timeout", key="tool.web.timeout", params={"seconds": timeout}
                    ) from err
                except httpx.HTTPError as err:
                    raise ToolError(
                        "network",
                        key="tool.web.network",
                        params={"host": target.host},
                        message=str(err),
                    ) from err
        raise ToolError("validation", key="tool.web.redirects", params={"host": target.host})
    except httpx.InvalidURL as err:
        raise ToolError("validation", key="tool.web.host", params={"host": target.host}) from err


def _page(response: httpx.Response, tr: Translator) -> _Page:
    """Проверить ответ и прочесть не больше лимита §7 («200 КБ, только текст»)."""
    ctype = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    code = response.status_code
    if code == 404:
        raise ToolError("not_found", key="tool.web.status", params={"code": code})
    if code >= 400:
        raise ToolError("network", key="tool.web.status", params={"code": code})
    if not _is_text(ctype):
        raise ToolError(
            "binary",
            key="tool.web.nontext" if ctype else "tool.web.unknown_type",
            params={"type": ctype},
        )
    body = bytearray()
    total = 0
    truncated = False
    for chunk in response.iter_bytes():
        total += len(chunk)
        room = WEB_MAX_BYTES - len(body)
        if room > 0:
            body.extend(chunk[:room])
        if total > WEB_MAX_BYTES:
            truncated = True
            break
    raw = bytes(body)
    if looks_binary(raw[:SNIFF_BYTES]):
        raise ToolError("binary", key="tool.web.unknown_type", params={"type": ""})
    text = _decode(raw, response)
    if not ctype or "html" in ctype or ctype.endswith(TEXT_SUFFIXES):
        text = html_to_text(text)
    declared = _declared_length(response)
    dropped = max(0, declared - WEB_MAX_BYTES) if declared and truncated else 0
    return _Page(text=text.strip(), kept=len(raw), dropped=dropped, truncated=truncated)


def _is_text(ctype: str) -> bool:
    """Текстовый ли тип. Пустой считаем текстом: дальше решит сэмпл байтов (§7)."""
    if not ctype:
        return True
    if ctype in TEXT_TYPES:
        return True
    if ctype.startswith("text/"):
        return True
    return ctype.endswith(TEXT_SUFFIXES) and not ctype.startswith("image/")


def _declared_length(response: httpx.Response) -> int:
    """`Content-Length` или 0 — чтобы «обрезано» называло настоящие байты."""
    raw = response.headers.get("content-length", "")
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


def _decode(raw: bytes, response: httpx.Response) -> str:
    """Разкодировать тело: charset из заголовка, иначе UTF-8 с заменой."""
    encoding = (response.encoding or "utf-8").lower()
    try:
        return raw.decode(encoding, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def _is_public(raw: str) -> bool:
    """Публичный ли адрес: ни loopback, ни приватная сеть, ни link-local (§7).

    ``is_global`` уже отсекает частных, зарезервированные, multicast и ``0.0.0.0``;
    IPv4-отображённые адреса (``::ffff:127.0.0.1``) смотрим по вложенной четвёрке.
    """
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return bool(addr.ipv4_mapped.is_global)
    return bool(addr.is_global)


class _Stripper(HTMLParser):
    """HTML → текст: теги-блоки дают строку, служебные теги выпадают целиком."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in SKIP_TAGS:
            self._skip += 1
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    """Вытащить читаемый текст из HTML или XML (§7: модели и речи нужен текст).

    Скрипты и стили выкидываются, пустые строки схлопываются в одну: скринридер
    читает вывод как обычный текст, и простыня из 500 строк «\\n» была бы пыткой.
    """
    parser = _Stripper()
    parser.feed(markup)
    parser.close()
    lines: list[str] = []
    for line in "".join(parser.parts).splitlines():
        text = " ".join(line.split())
        if text or (lines and lines[-1]):
            lines.append(text)
    return "\n".join(lines).strip()


__all__ = [
    "ALLOWED_SCHEMES",
    "BLOCKED_HOSTS",
    "BLOCKED_SUFFIXES",
    "SNIFF_BYTES",
    "TEXT_TYPES",
    "WEB_FETCH",
    "WEB_MAX_BYTES",
    "WEB_MAX_REDIRECTS",
    "WEB_TIMEOUT_S",
    "Guard",
    "Resolver",
    "Target",
    "html_to_text",
    "resolve_host",
    "web_tools",
]
