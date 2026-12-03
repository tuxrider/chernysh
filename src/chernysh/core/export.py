"""Выгрузка диалога: ``.md``, ``.txt``, ``.html`` (ТЗ §6.2, §6.3).

Хранение — в :mod:`chernysh.core.session`, здесь только сборка файла. Три
правила ТЗ определяют модуль:

* **Формат по назначению** (§6.3): md сохраняет разметку модели, txt — обычный
  текст без звёздочек, html — семантические блоки с экранированием.
* **Провайдер указан** (§6.3): модель, которой написан ответ, стоит в шапке —
  через два месяца по файлу надо понимать, чья это работа.
* **Секретов в файле нет** (§1.2 правило 5): в историю попадает текст
  пользователя, а в него иногда вставляют токены. :func:`mask_secrets`
  вырезает их до записи на диск; в базе строка остаётся как есть — пользователь
  вправе видеть то, что сам набрал, а вот файл уходит наружу.

Речевые нормы (какие слова произносить) живут в ``a11y/speakable``; здесь —
что лежит в файле, поэтому названия ролей берутся из каталога локалей.
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from chernysh.i18n import translator

if TYPE_CHECKING:
    from chernysh.core.session import Entry, Session

#: формат выгрузки (§6.3)
ExportFormat = Literal["md", "txt", "html"]

#: чем заменяем секрет, когда локаль не задана (§17.5: в файле маска — слово языка)
MASK = "«скрыто»"

#: заголовок файла, когда диалог без названия
UNTITLED = "Chernysh"

#: кусок, похожий на значение credentials: латиница, цифры и служебные знаки
_CRED = r"[A-Za-z0-9_\-./+]{8,}"

#: место маски в шаблоне замены (сама маска приходит из локали)
_SLOT = "\x00"

#: порядок важен: сначала явные префиксы, потом голые длинные строки
_SECRETS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Authorization: Bearer <token> / Basic <base64>
    (re.compile(rf"(?i)\b(bearer|basic)\s*[:=]?\s*{_CRED}"), rf"\1 {_SLOT}"),
    # token: <значение>, api_key=<значение>
    (
        re.compile(r"(?i)\b(token|api[_ -]?key|access_token|refresh_token)\b\s*[:=]\s*\S+"),
        rf"\1: {_SLOT}",
    ),
    # пароль в выводе one-line
    (re.compile(r"(?i)\b(password|secret|client_secret)\b\s*[:=]\s*\S+"), rf"\1: {_SLOT}"),
    # ключи вида sk-…
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), _SLOT),
    # длинные hex-строки (отпечатки, ключи подписи)
    (re.compile(r"\b[0-9a-fA-F]{32,}\b"), _SLOT),
    # длинные base64-строки с паддингом (границы вручную: ``=`` — не \b)
    (re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{40,}={1,2}(?![A-Za-z0-9+/=])"), _SLOT),
)


def mask_secrets(text: str, *, mask: str = MASK) -> str:
    """Заменить похожее на секрет в одну маску (§1.2 правило 5, §7).

    Args:
        text: исходный кусок.
        mask: чем заменить — без знаков разметки, иначе txt-выгрузка начнёт
            маскироваться сама собой (§6.3: txt читает брайль).

    Returns:
        Тот же текст, где токены, ключи и длинные hex/base64-строки заменены на
        :paramref:`mask`. Обычная проза не меняется.
    """
    out = text
    for pattern, repl in _SECRETS:
        out = pattern.sub(repl.replace(_SLOT, mask), out)
    return out


def filename(session: Session | None, fmt: ExportFormat, *, when: str = "") -> str:
    """Имя файла выгрузки: ``chernysh-YYYY-MM-DD-HHMM.<fmt>`` (§6.2).

    Args:
        session: диалог (или ``None``) — берётся время последнего изменения.
        fmt: расширение.
        when: явная метка вместо времени диалога — для тестов.
    """
    stamp = when or (session.updated_at if session is not None else "") or _now()
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        moment = datetime.now(UTC)
    if moment.tzinfo is not None:
        moment = moment.astimezone()
    return f"chernysh-{moment:%Y-%m-%d-%H%M}.{fmt}"


def render(session: Session, entries: Sequence[Entry], fmt: ExportFormat, locale: str = "") -> str:
    """Собрать содержимое файла.

    Args:
        session: диалог — заголовок, модель, время.
        entries: сообщения по порядку.
        fmt: ``md`` | ``txt`` | ``html``.
        locale: язык подписей; пусто — дефолтный каталог (§17.5).

    Returns:
        Готовый текст файла (LF, финальный перевод строки).

    Raises:
        ValueError: формат не из списка.
    """
    head = _header(session, locale)
    rows = [entry for entry in entries if entry.role != "system"]
    match fmt:
        case "md":
            return _md(head, rows)
        case "txt":
            return _txt(head, rows)
        case "html":
            return _html(head, rows, locale)
        case _:
            raise ValueError(f"формат экспорта неизвестен: {fmt}")


class _Head:
    """Шапка файла: заголовок, подписи ролей, модель, маска секретов."""

    def __init__(self, title: str, user: str, assistant: str, model: str, mask: str) -> None:
        self.title = title
        self.user = user
        self.assistant = assistant
        self.model = model
        self.mask = mask

    def who(self, role: str) -> str:
        return self.user if role == "user" else self.assistant

    def clean(self, text: str) -> str:
        """Секреты — под маску локали; в файл они не идут (§1.2 правило 5)."""
        return mask_secrets(text, mask=self.mask)


def _header(session: Session, locale: str) -> _Head:
    tr = translator(locale or None)
    day = session.updated_at[:10]
    title = f"{session.title or UNTITLED} — {day}".strip(" —")
    model = ""
    if session.model:
        model = f"{tr.t('cli.export.model')}: {session.model}"
    return _Head(
        title,
        tr.t("cli.prompt").rstrip(" :"),
        tr.t("cli.answer").rstrip(" :"),
        model,
        tr.t("cli.export.masked"),
    )


def _md(head: _Head, rows: Sequence[Entry]) -> str:
    """Markdown: разметку модели не трогаем (§6.3)."""
    lines = [f"# {head.title}", ""]
    for entry in rows:
        lines += [f"**{head.who(entry.role)}:**", "", head.clean(entry.content).strip(), ""]
    if head.model:
        lines += ["---", "", head.model, ""]
    return "\n".join(lines).rstrip() + "\n"


def _txt(head: _Head, rows: Sequence[Entry]) -> str:
    """Plain text: знаки разметки убираем, текст читаем вслух глазами."""
    lines = [head.title, ""]
    for entry in rows:
        lines += [f"{head.who(entry.role)}:", _plain(head, entry.content), ""]
    if head.model:
        lines += [head.model, ""]
    return "\n".join(lines).rstrip() + "\n"


def _html(head: _Head, rows: Sequence[Entry], locale: str) -> str:
    """HTML: секция на реплику, всё экранировано (§6.3)."""
    parts = [
        "<!DOCTYPE html>",
        f'<html lang="{locale or "ru"}">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{html.escape(head.title)}</title>",
        "<style>",
        "body{font:16px/1.5 system-ui;margin:2rem auto;max-width:46rem}",
        "section{margin-block:1.5rem}",
        "h2{font-size:1rem;margin:0;color:#555}",
        "pre{white-space:pre-wrap;font:inherit;margin:.25rem 0 0}",
        "footer{color:#777;margin-top:2rem}",
        "</style>",
        "</head>",
        "<body>",
        f"<h1>{html.escape(head.title)}</h1>",
    ]
    for entry in rows:
        parts += [
            "<section>",
            f"<h2>{html.escape(head.who(entry.role))}</h2>",
            f"<pre>{html.escape(head.clean(entry.content).strip())}</pre>",
            "</section>",
        ]
    if head.model:
        parts.append(f"<footer>{html.escape(head.model)}</footer>")
    parts += ["</body>", "</html>", ""]
    return "\n".join(parts)


def _plain(head: _Head, text: str) -> str:
    """Снять inline-разметку: ``**жирный**`` → ``жирный`` (§6.3: txt — plain).

    Маска ставится после снятия разметки, иначе она съелась бы как ``**``.
    """
    out = text.strip()
    for mark in ("**", "__", "~~", "`"):
        out = out.replace(mark, "")
    return mask_secrets(out, mask=head.mask)


def _now() -> str:
    from chernysh.core.session import now_iso

    return now_iso()


__all__ = ["MASK", "UNTITLED", "ExportFormat", "filename", "mask_secrets", "render"]
