"""Нормализация текста для речи (ТЗ §8, правила 4–6).

Канал речи читает то, что человек понял бы на слух:

* §8, п. 4 — в речь не попадают ``**``, ```` ` ````, ``#``, ``|``, стрелки,
  URL-кодировки, эмодзи и длинные hex-токены (хэщи, ключи, ID);
* §8, п. 5 — пути читаются по сегментам («C, двоеточие, обратный слэш, Users»),
  ``snake_case`` — словами, даты ``25.03.2024`` — прописью, сокращения
  (``т.д.``, ``см.``, ``рис.``) раскрываются, числа с пробелами остаются как есть;
* §8, п. 6 — код и таблицы целиком не читаются: вставка «Фрагмент кода, четыре
  строки. Сказать полностью?», а сам блок возвращается в :attr:`Speakable.blocks`
  для ``F9``/«да».

Числа модуль не переиначивает: golden-строки §8.2 («Шаг 2.», «через 12 секунд»,
«добавлено 3 строки») содержат цифры — слова до 20 подставляет вызывающая сторона
через :func:`chernysh.i18n.num_words`, иначе приёмка §8.2 разошлась бы с речью.

``verbosity`` (ТЗ §8, п. 5, ``F8``) выбирает, сколько латиницы произносить:

* ``brief`` — из пути звучит только имя файла: меньше слов, суть та же;
* ``normal`` — путь по сегментам, идентификаторы словами, читается целиком;
* ``detailed`` — как ``normal``, плюс заглавные аббревиатуры по буквам
  («PDF» → «П Д Ф»). Только короткие (до 4 букв): ``README``, ``Dockerfile`` —
  имена файлов, §8.2 требует произносить их целиком.

Модуль не импортирует ``core`` и ``config`` (правила слоёв ТЗ §2): локаль и
настройки приходят параметрами, переводчик создаётся в composition root.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import unquote

from chernysh.i18n import Translator, translator

#: режим подробности речи (ТЗ §8, п. 5, клавиша ``F8``)
Verbosity = Literal["brief", "normal", "detailed"]

#: hex-токены длиннее этого не произносятся (SHA, ключи, идентификаторы) — ТЗ §8, п. 4
HEX_MIN_LEN = 32
#: сокращения, раскрываемые словами (ТЗ §8, п. 5); значение — ключ каталога
ABBREVIATION_KEYS = {
    "т.д.": "abbr.td",
    "т.п.": "abbr.tp",
    "см.": "abbr.sm",
    "рис.": "abbr.ris",
    "г.": "abbr.g",
    "ул.": "abbr.ul",
    "др.": "abbr.dr",
    "руб.": "abbr.rub",
}
#: стрелки читаются словом; прочие знаки разметки молча исчезают (ТЗ §8, п. 4)
ARROWS = "→←↔⇒⇐⇄↑↓↦⟶➜⇛"
#: хвостовая пунктуация не входит в путь
TRAILING = ".,;:!?)»…'"

_FENCE = re.compile(r"(?:```|~~~)[^\n]*\n(.*?)(?:```|~~~)[ \t]*|(?:```|~~~)[^\n]*\n(.*?)\Z", re.S)
#: разделитель столбцов таблицы: ``|---|---|`` в счётчик строк не идёт
_TABLE_SEP = re.compile(r"^\s*\|?[\s:|-]*-[\s:|-]*\|?\s*$")
_LINK = re.compile(r"!?\[([^\]]*)\]\(([^)\s]*)[^)]*\)")
_HEADING = re.compile(r"^[ \t]*#{1,6}[ \t]+", re.M)
_QUOTE = re.compile(r"^[ \t]*>[ \t]?", re.M)
_HR = re.compile(r"^[ \t]*(?:[-*_][ \t]*){3,}[ \t]*$", re.M)
_BULLET = re.compile("^[ \t]*[-*+\u2022\u2023\u25e6\u2043\u00b7][ \t]+", re.M)
#: подчёркивание не трогаем: ``snake_case`` и ``__init__.py`` произносятся словами
_EMPHASIS = re.compile(
    r"(?:\*\*\*|\*\*|\*|~~~|~~)(?=\S)(.*?)(?<=\S)(?:\*\*\*|\*\*|\*|~~~|~~)",
    re.S,
)
_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!~|])")
_PCT = re.compile(r"[^\s\"'<>]*%[0-9A-Fa-f]{2}[^\s\"'<>]*")
_HEX = re.compile(rf"(?<![0-9A-Za-z])[0-9A-Fa-f]{{{HEX_MIN_LEN},}}(?![0-9A-Za-z])")
_EMOJI = re.compile("[\U0001f000-\U0001faff\U00002600-\U000027bf\U00002b00-\U00002bff\ufe0e\ufe0f]")
_MARKS = re.compile("[`|#\u2022\u2023\u25e6\u2043\u00b7\ufe0f]")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_URL_MASK = re.compile("\\x01(\\d+)\\x01")
_PLACEHOLDER = re.compile("\x00(\\d+)\x00")

#: винчестерный путь; lookbehind не даёт ``https:`` притвориться диском ``s:``
_WIN_PATH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\"'<>|?*]*")
#: относительные пути не раскладываем: «файл src/app.py» остаётся как в §8.2
_ABS_PATH = re.compile(r"(?<![\w~:./])[~]?[/\\][^\s\"'<>|?*]+")
_SEP_SPLIT = re.compile(r"([\\/])")
_SNAKE = re.compile(r"[A-Za-zА-Яа-я][A-Za-zА-Яа-я0-9]*(?:_[A-Za-zА-Яа-я0-9]+)+")
_KEBAB = re.compile(r"[A-Za-z]{2,}(?:-[A-Za-z]{2,})+")
_ACRONYM = re.compile(r"(?<![A-Za-z])[A-Z]{2,4}(?![A-Za-z])")
_DATE = re.compile(r"(?<![\d.])(\d{1,2})[./](\d{1,2})[./](\d{2,4})(?![\d.])")
_CYRILLIC = re.compile("[А-Яа-яЁё]")
_ABBREV_LIST = "|".join(re.escape(k) for k in sorted(ABBREVIATION_KEYS, key=len, reverse=True))
_ABBREV = re.compile(f"(?<![\\w.])({_ABBREV_LIST})(?!\\w)", re.I)


@dataclass(frozen=True, slots=True)
class SkippedBlock:
    """Кусок, который в речь целиком не идёт (ТЗ §8, п. 6).

    Attributes:
        kind: ``code`` — блок кода, ``table`` — таблица.
        lines: сколько строк произнесено не было.
        text: оригинальный текст блока для ``F9``/«сказать полностью».
    """

    kind: Literal["code", "table"]
    lines: int
    text: str


@dataclass(frozen=True, slots=True)
class Speakable:
    """Результат нормализации: что произносить и что было пропущено."""

    text: str
    blocks: tuple[SkippedBlock, ...] = ()

    def __str__(self) -> str:
        return self.text

    @property
    def is_empty(self) -> bool:
        """Произносить нечего — например, в ответе был только код."""
        return not self.text.strip()


def speakable(
    text: str,
    *,
    tr: Translator | None = None,
    verbosity: Verbosity = "normal",
) -> Speakable:
    """Собрать строку для озвучки (ТЗ §8, п. 4–6).

    Args:
        text: предложение или кусок стрима от чанкера.
        tr: переводчик локали; по умолчанию — :data:`chernysh.i18n.DEFAULT_LOCALE`.
        verbosity: подробности про латиницу и пути (ТЗ §8, п. 5, ``F8``).

    Returns:
        :class:`Speakable`: готовый к произнесению текст плюс пропущенные блоки.

    Example:
        >>> speakable("**Готово** → файл `src/app.py`").text
        'Готово стрелка файл src/app.py'
    """
    catalogue = tr or translator()
    body, blocks = _extract_blocks(text)
    body = strip_markup(body, tr=catalogue)
    body = read_paths(body, tr=catalogue, verbosity=verbosity)
    body = read_identifiers(body, tr=catalogue, verbosity=verbosity)
    body = read_dates(body, tr=catalogue)
    body = expand_abbreviations(body, tr=catalogue)
    return Speakable(text=_restore(body, blocks, tr=catalogue), blocks=blocks)


def strip_markup(text: str, *, tr: Translator | None = None) -> str:
    """Убрать знаки разметки, оставив произносимые слова (ТЗ §8, п. 4).

    Args:
        text: исходный текст.
        tr: переводчик — нужен для слова «стрелка» вместо ``→``.

    Returns:
        Текст без ``**``, ``#``, ``|``, обратных кавычек, эмодзи и hex-токенов.
    """
    catalogue = tr or translator()
    out = _ESCAPE.sub(r"\1", text)
    out = _LINK.sub(lambda m: m.group(1) or m.group(2), out)
    urls: list[str] = []

    def hide(match: re.Match[str]) -> str:
        """Спрятать URL под маскировщик: ниже он бы развалился на «путь»."""
        urls.append(_clean_url(match.group(0)))
        return f"\x01{len(urls) - 1}\x01"

    out = _URL.sub(hide, out)
    out = _HR.sub(" ", out)
    out = _HEADING.sub("", out)
    out = _QUOTE.sub("", out)
    out = _BULLET.sub("", out)
    out = _EMPHASIS.sub(r"\1", out)
    out = _MARKS.sub(" ", out)
    out = _PCT.sub(lambda m: unquote(m.group(0)).replace(" ", ""), out)
    out = _HEX.sub(catalogue.t("speech.long_token"), out)
    out = _EMOJI.sub("", out)
    for arrow in ARROWS:
        out = out.replace(arrow, f" {catalogue.t('sym.arrow')} ")
    return _tidy(_URL_MASK.sub(lambda m: urls[int(m.group(1))], out))


def _clean_url(raw: str) -> str:
    """URL остаётся URL-ом: снимается хвостовая пунктуация, разворачивается %20 (§8, п. 4)."""
    tail = ""
    while raw and raw[-1] in TRAILING + ")],":
        tail = raw[-1] + tail
        raw = raw[:-1]
    return unquote(raw) + tail


def read_paths(text: str, *, tr: Translator | None = None, verbosity: Verbosity = "normal") -> str:
    """Абсолютные пути — по сегментам (ТЗ §8, п. 5); относительные не трогаем.

    Относительный путь («файл src/app.py») остаётся как написан: такие имена есть
    в golden-строках §8.2, и скринридер читает их сам.

    Args:
        text: исходный текст.
        tr: переводчик слов-разделителей.
        verbosity: ``brief`` — произносим только имя файла.

    Returns:
        Текст, где абсолютные пути читаются словами.
    """
    catalogue = tr or translator()

    def replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        tail = ""
        while raw and raw[-1] in TRAILING:
            tail = raw[-1] + tail
            raw = raw[:-1]
        segments = _path_segments(raw, tr=catalogue)
        if not segments:
            return match.group(0)
        if verbosity == "brief":
            return segments[-1] + tail
        return ", ".join(segments) + tail

    return _ABS_PATH.sub(replace, _WIN_PATH.sub(replace, text))


def _path_segments(raw: str, *, tr: Translator) -> list[str]:
    parts: list[str] = []
    if re.match(r"^[A-Za-z]:", raw):
        parts.extend((raw[0].upper(), tr.t("sym.colon")))
        raw = raw[2:]
    elif raw.startswith("~"):
        parts.append(tr.t("sym.tilde"))
        raw = raw[1:]
    for chunk in _SEP_SPLIT.split(raw):
        if chunk in ("/", "\\"):
            parts.append(tr.t("sym.slash" if chunk == "/" else "sym.backslash"))
        elif chunk:
            parts.append(chunk)
    return parts


def read_identifiers(
    text: str,
    *,
    tr: Translator | None = None,
    verbosity: Verbosity = "normal",
) -> str:
    """``snake_case`` и ``kebab-case`` — словами (ТЗ §8, п. 5).

    Args:
        text: исходный текст.
        tr: переводчик локали (пока не нужен, принят ради единой сигнатуры).
        verbosity: ``detailed`` читает заглавные аббревиатуры по буквам
            (не длиннее четырёх: ``README`` остаётся словом, §8.2).

    Returns:
        Текст, где ``get_user_name`` произносится как «get user name».
    """
    del tr
    out = _SNAKE.sub(lambda m: m.group(0).replace("_", " "), text)
    out = _KEBAB.sub(lambda m: m.group(0).replace("-", " "), out)
    if verbosity == "detailed" and _CYRILLIC.search(out):
        out = _ACRONYM.sub(lambda m: " ".join(m.group(0)), out)
    return out


def read_dates(text: str, *, tr: Translator | None = None) -> str:
    """Даты ``25.03.2024`` — прописью по правилам локали (ТЗ §8, п. 5).

    Args:
        text: исходный текст.
        tr: переводчик локали дат.

    Returns:
        Текст с произнесёнными датами; невозможные даты (``99.99.2024``) как были.
    """
    catalogue = tr or translator()

    def replace(match: re.Match[str]) -> str:
        day, month, year = (int(match.group(i)) for i in (1, 2, 3))
        if year < 100:
            year += 2000 if year < 70 else 1900
        if not 1 <= day <= 31 or not 1 <= month <= 12:
            return match.group(0)
        return catalogue.date(day, month, year)

    return _DATE.sub(replace, text)


def expand_abbreviations(text: str, *, tr: Translator | None = None) -> str:
    """Раскрыть сокращения (ТЗ §8, п. 5): «см.» → «смотри».

    Args:
        text: исходный текст.
        tr: переводчик каталога ``abbr.*``.

    Returns:
        Текст, где известные сокращения заменены словами вместе с точкой: точку
        произносит слово, а чанкер (§8.1) и так не рвёт на ней предложение.
    """
    catalogue = tr or translator()

    def replace(match: re.Match[str]) -> str:
        word = catalogue.t(ABBREVIATION_KEYS[match.group(1).lower()])
        # «См.» в начале фразы обязано остаться с большой: речь начинается с интонацией
        if match.group(1)[0].isupper() and word[:1].islower():
            word = word[0].upper() + word[1:]
        return word

    return _ABBREV.sub(replace, text)


def notice(block: SkippedBlock, *, tr: Translator | None = None) -> str:
    """Фраза-вставка про пропущенный блок (ТЗ §8, п. 6).

    Args:
        block: пропущенный блок.
        tr: переводчик локали.

    Returns:
        «Фрагмент кода, четыре строки. Сказать полностью?» — форма падежа из
        каталога, число словами до 20 (§8.2).
    """
    catalogue = tr or translator()
    key = "speech.code_notice" if block.kind == "code" else "speech.table_notice"
    return catalogue.t(key, count=catalogue.count("unit.line", block.lines))


def _extract_blocks(text: str) -> tuple[str, tuple[SkippedBlock, ...]]:
    """Вынести код и таблицы под плейсхолдеры, чтобы нормализация их не трогала."""
    blocks: list[SkippedBlock] = []

    def placeholder(block: SkippedBlock) -> str:
        blocks.append(block)
        return f"\x00{len(blocks) - 1}\x00"

    def take_code(match: re.Match[str]) -> str:
        body = match.group(1) if match.group(1) is not None else match.group(2)
        lines = [line for line in body.splitlines() if line.strip()]
        return placeholder(SkippedBlock(kind="code", lines=max(1, len(lines)), text=body.rstrip()))

    out = _FENCE.sub(take_code, text)
    return _extract_tables(out, placeholder), tuple(blocks)


def _extract_tables(text: str, placeholder: Callable[[SkippedBlock], str]) -> str:
    lines = text.split("\n")
    out: list[str] = []
    index = 0
    while index < len(lines):
        if not _is_table_row(lines[index]):
            out.append(lines[index])
            index += 1
            continue
        start = index
        while index < len(lines) and _is_table_row(lines[index]):
            index += 1
        rows = [row for row in lines[start:index] if not _TABLE_SEP.match(row)]
        out.append(
            placeholder(
                SkippedBlock(
                    kind="table",
                    lines=max(1, len(rows)),
                    text="\n".join(lines[start:index]),
                )
            )
        )
    return "\n".join(out)


def _is_table_row(line: str) -> bool:
    return bool(line.strip()) and line.count("|") >= 2


def _restore(body: str, blocks: tuple[SkippedBlock, ...], *, tr: Translator) -> str:
    return _tidy(_PLACEHOLDER.sub(lambda m: notice(blocks[int(m.group(1))], tr=tr), body))


def _tidy(text: str) -> str:
    """Схлопнуть пробелы, не трогая числа с пробелами («1 000» — ТЗ §8, п. 5)."""
    out = re.sub(r"[ \t]+", " ", text)
    out = re.sub(r" ?\n ?", "\n", out)
    return out.strip()


__all__ = [
    "ABBREVIATION_KEYS",
    "ARROWS",
    "HEX_MIN_LEN",
    "SkippedBlock",
    "Speakable",
    "Verbosity",
    "expand_abbreviations",
    "notice",
    "read_dates",
    "read_identifiers",
    "read_paths",
    "speakable",
    "strip_markup",
]
