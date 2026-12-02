"""i18n — единый источник пользовательских строк (ТЗ §17.5).

Русские литералы UI в коде запрещены: строки берутся из каталога через
:class:`Translator`. Модуль не держит изменяемого глобального состояния
(текущая локаль, «синглтон перевода»): переводчик создаётся в composition root
из конфига и передаётся в ядро явно — так golden-тесты речи (§8.2) собирают
оба каталога без сброса глобалов между тестами.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from . import en, ru

CATALOGS: Mapping[str, Mapping[str, str]] = {"ru": ru.MESSAGES, "en": en.MESSAGES}

DEFAULT_LOCALE = "ru"

_UNITS = (
    "ноль",
    "один",
    "два",
    "три",
    "четыре",
    "пять",
    "шесть",
    "семь",
    "восемь",
    "девять",
    "десять",
    "одиннадцать",
    "двенадцать",
    "тринадцать",
    "четырнадцать",
    "пятнадцать",
    "шестнадцать",
    "семнадцать",
    "восемнадцать",
    "девятнадцать",
)
_TENS = {"2": "двадцать", "3": "тридцать", "4": "сорок", "5": "пятьдесят", "6": "шестьдесят"}


@dataclass(frozen=True, slots=True)
class Translator:
    """Неизменяемый переводчик одной локали."""

    locale: str = DEFAULT_LOCALE

    def catalog(self) -> Mapping[str, str]:
        return CATALOGS.get(self.locale, CATALOGS[DEFAULT_LOCALE])

    def has(self, key: str) -> bool:
        return key in self.catalog() or key in CATALOGS[DEFAULT_LOCALE]

    def t(self, key: str, **kwargs: Any) -> str:
        """Строка локали; при пропуске — фолбэк на ``ru``, затем сам ключ.

        Args:
            key: идентификатор строки.
            **kwargs: аргументы форматирования (``{n}``, ``{url}``).

        Returns:
            Готовую строку. Пустой строки не возвращает — вместо неё ключ.
        """
        raw = self.catalog().get(key) or CATALOGS[DEFAULT_LOCALE].get(key)
        if raw is None:
            return key
        try:
            return raw.format(**kwargs) if kwargs else raw
        except (KeyError, IndexError, ValueError):
            return raw

    def phrase(self, key: str, **kwargs: Any) -> str:
        """Как :meth:`t`, но неизвестный ключ даёт пустую строку (для хинтов)."""
        if not self.has(key):
            return ""
        return self.t(key, **kwargs)


def translator(locale: str | None = None) -> Translator:
    """Фабрика: неизвестная локаль молча падает на ``ru`` (ТЗ §1)."""
    key = locale or DEFAULT_LOCALE
    return Translator(key if key in CATALOGS else DEFAULT_LOCALE)


def available() -> tuple[str, ...]:
    return tuple(CATALOGS)


def num_words(value: int, *, capitalize: bool = False) -> str:
    """Число словами до 20, дальше цифрами (ТЗ §8.2, приложение B).

    Используется каналом речи в Ф1; в ``Event.payload`` ядро кладёт цифры.

    Args:
        value: число.
        capitalize: большая буква — для чисел в начале предложения
            («Ответ готов. Пять предложений.»).
    """
    words = _spelled(value)
    if capitalize and words:
        words = words[0].upper() + words[1:]
    return words


def _spelled(value: int) -> str:
    if 0 <= value <= 19:
        return _UNITS[value]
    if 20 <= value <= 69:
        tens, unit = divmod(value, 10)
        word = _TENS.get(str(tens))
        if word is not None:
            return f"{word} {_UNITS[unit]}".rstrip() if unit else word
    return str(value)


__all__ = ["CATALOGS", "DEFAULT_LOCALE", "Translator", "available", "num_words", "translator"]
