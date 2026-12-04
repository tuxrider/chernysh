"""i18n — единый источник пользовательских строк (ТЗ §17.5).

Русские литералы UI в коде запрещены: строки берутся из каталога через
:class:`Translator`. Модуль не держит изменяемого глобального состояния
(текущая локаль, «синглтон перевода»): переводчик создаётся в composition root
из конфига и передаётся в ядро явно — так golden-тесты речи (§8.2) собирают
оба каталога без сброса глобалов между тестами.

Зависящие от языка *данные* — числительные, падежные формы, даты (§8.2, §8, п. 5) —
живут в модулях локалей, а не в логике: ``a11y/speakable.py`` вызывает
:meth:`Translator.date` и :meth:`Translator.count` вместо ветвления
«если локаль русская». Протокол :class:`LocaleModule` описывает этот контракт,
чтобы ``mypy --strict`` ловил недостающую функцию в новой локали.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from . import en, ru

DEFAULT_LOCALE = "ru"


class LocaleModule(Protocol):
    """Минимум локали: словарь строк + то, для чего словаря мало."""

    MESSAGES: dict[str, str]

    def num_words(self, value: int, *, capitalize: bool = False, gender: str = "m") -> str:
        """Число так, как его принято произносить в этой локали (§8.2)."""
        ...

    def unit_gender(self, key: str) -> str:
        """Род единицы (``m``/``f``/``n``): «две строки», а не «два строки» (§8, п. 6)."""
        ...

    def plural_index(self, value: int, forms: int) -> int:
        """Индекс формы множественного числа среди ``forms`` вариантов."""
        ...

    def date_phrase(self, day: int, month: int, year: int) -> str:
        """Дата прописью (ТЗ §8, п. 5)."""
        ...


LOCALES: Mapping[str, LocaleModule] = {"ru": ru, "en": en}

#: разделитель падежных форм в ``unit.*``; ``|`` занят ТЗ §8, п. 4 — он запрещён в речи
PLURAL_SEP = ";"

CATALOGS: Mapping[str, Mapping[str, str]] = {name: mod.MESSAGES for name, mod in LOCALES.items()}


def _module(locale: str) -> LocaleModule:
    return LOCALES.get(locale, LOCALES[DEFAULT_LOCALE])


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
            **kwargs: аргументы форматирования (``{n}``, ``{url}``); имя ``key``
                занято первым параметром, поэтому слот ``{key}`` в строке
                заполнить нельзя — такие слоты называют ``{cap}``, ``{name}``.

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

    def num(
        self,
        value: int,
        *,
        capitalize: bool = False,
        gender: str = "m",
        spell: bool = True,
    ) -> str:
        """Число словами там, где локаль этого требует (ТЗ §8.2).

        Args:
            value: число.
            capitalize: большая буква первой формы.
            gender: согласование с родом единицы измерения.
            spell: False — цифрами. Нужно потому, что §7 и golden-строка §8.2
                про подтверждение показывают «добавлено 3 строки», а примечание к
                §8.2 — словами до 20; расхождение зафиксировано в ADR-0015.
        """
        if not spell:
            return str(value)
        return _module(self.locale).num_words(value, capitalize=capitalize, gender=gender)

    def count(self, key: str, value: int, *, capitalize: bool = False, spell: bool = True) -> str:
        """«четыре строки» / «два шага» — число с формой падежа и родом.

        Args:
            key: каталожный ключ вида ``unit.line`` со значениями
                ``строка;строки;строк`` (формы разделяются :data:`PLURAL_SEP`).
            value: число.
            capitalize: большая буква первой формы — для начала предложения
                («Пять предложений.»).
            spell: False — цифрами с той же формой падежа («3 строки»), как это
                напечатано в §7 и в golden-строке подтверждения.

        Returns:
            Готовую фразу; неизвестный ключ отдаёт только число.
        """
        raw = self.catalog().get(key) or CATALOGS[DEFAULT_LOCALE].get(key)
        module = _module(self.locale)
        number = self.num(value, capitalize=capitalize, gender=module.unit_gender(key), spell=spell)
        if raw is None:
            return number
        forms = raw.split(PLURAL_SEP)
        return f"{number} {forms[module.plural_index(value, len(forms))]}"

    def date(self, day: int, month: int, year: int) -> str:
        """Дата прописью по правилам локали (ТЗ §8, п. 5)."""
        return _module(self.locale).date_phrase(day, month, year)


def translator(locale: str | None = None) -> Translator:
    """Фабрика: неизвестная локаль молча падает на ``ru`` (ТЗ §1)."""
    key = locale or DEFAULT_LOCALE
    return Translator(key if key in CATALOGS else DEFAULT_LOCALE)


def available() -> tuple[str, ...]:
    return tuple(CATALOGS)


def num_words(value: int, *, capitalize: bool = False) -> str:
    """Число словами по дефолтной локали — см. :meth:`Translator.num`.

    Ядро кладёт в ``Event.payload`` цифры; произносит речь (ТЗ §8.2).
    """
    return ru.num_words(value, capitalize=capitalize)


__all__ = [
    "CATALOGS",
    "DEFAULT_LOCALE",
    "LOCALES",
    "PLURAL_SEP",
    "LocaleModule",
    "Translator",
    "available",
    "num_words",
    "translator",
]
