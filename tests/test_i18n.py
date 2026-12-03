"""Языковые примитивы i18n: падеж, род, дата, аббревиатуры (ТЗ §8.2, §8, п. 5).

Логика речи не должна ветвиться по локали — она вызывает эти методы, а
разницу знают модули локалей. Здесь проверяется именно контракт примитивов
и что ``en`` не требует от звена ничего русского.
"""

from __future__ import annotations

import pytest

from chernysh.i18n import CATALOGS, PLURAL_SEP, translator


def test_ru_plural_forms_follow_the_number() -> None:
    """Одна строка / две строки / пять строк — форма берётся из каталога."""
    tr = translator("ru")
    assert tr.count("unit.line", 1) == "одна строка"
    assert tr.count("unit.line", 2) == "две строки"
    assert tr.count("unit.line", 4) == "четыре строки"
    assert tr.count("unit.line", 5) == "пять строк"
    assert tr.count("unit.line", 11) == "одиннадцать строк"
    assert tr.count("unit.line", 21) == "21 строка"


def test_ru_gender_follows_the_unit() -> None:
    """Род единицы: «две ошибки», но «два шага» (§8, п. 6)."""
    tr = translator("ru")
    assert tr.count("unit.error", 2) == "две ошибки"
    assert tr.count("unit.step", 2) == "два шага"
    assert tr.count("unit.second", 1) == "одна секунда"


def test_ru_number_caps_for_a_sentence_start() -> None:
    """Число в начале фразы — с большой буквы (§8.2: «Пять предложений.»)."""
    tr = translator("ru")
    assert tr.count("unit.line", 4, capitalize=True) == "Четыре строки"
    assert tr.count("unit.sentence", 21, capitalize=True) == "21 предложение"


def test_en_counts_with_digits_and_no_gender() -> None:
    tr = translator("en")
    assert tr.count("unit.line", 1) == "1 line"
    assert tr.count("unit.line", 2) == "2 lines"
    assert tr.num(7) == "7"


def test_unknown_unit_key_degrades_to_a_bare_number() -> None:
    """Ключ без формы падежа не должен ломать фразу или падать."""
    assert translator("ru").count("unit.missing", 3) == "три"


def test_large_numbers_stay_digits_but_keep_the_case_form() -> None:
    """Слова нужны до 20 (§8.2), дальше цифры — но падеж обязателен."""
    tr = translator("ru")
    assert tr.count("unit.line", 20) == "двадцать строк"
    assert tr.count("unit.line", 40) == "40 строк"
    assert tr.count("unit.line", 100) == "100 строк"
    assert tr.count("unit.line", 101) == "101 строка"


def test_neuter_unit_agrees_with_the_numeral() -> None:
    """«одно предложение», но «одна строка»: род берётся из локали, не из логики."""
    tr = translator("ru")
    assert tr.count("unit.sentence", 1) == "одно предложение"
    assert tr.count("unit.line", 1) == "одна строка"
    assert tr.count("unit.step", 1) == "один шаг"


def test_ru_date_is_spelled_in_genitive_case() -> None:
    """Дата прописью — ровно golden §8, п. 5, без лишнего «года»."""
    assert translator("ru").date(25, 3, 2024) == (
        "двадцать пятого марта две тысячи двадцать четвёртого"
    )


def test_en_date_is_spelled_the_english_way() -> None:
    """Звено зовёт ``tr.date`` и не ветвится по локали: у каждой свой порядок."""
    assert translator("en").date(25, 3, 2024) == "March 25, 2024"


@pytest.mark.parametrize("locale", sorted(CATALOGS))
def test_unit_forms_use_the_catalog_separator(locale: str) -> None:
    """`|` занят ТЗ §8, п. 4 (запрещён в речи), формы разделяются точкой с запятой."""
    for key, value in CATALOGS[locale].items():
        if key.startswith("unit."):
            assert PLURAL_SEP in value, key
            assert "|" not in value, key


def test_every_spoken_key_exists_in_english() -> None:
    """Речь англоязычного пользователя не должна звучать по-русски.

    CLI-строки (`doctor.*`, `config.*`) вправе отсутствовать и падать на `ru`
    — это проверяет test_spoken_golden; ключи `speech.*` обязаны быть в обоих.
    """
    missing = [
        key for key in CATALOGS["ru"] if key.startswith("speech.") and key not in CATALOGS["en"]
    ]
    assert not missing, missing


def test_english_is_translatable_without_touching_russian_data() -> None:
    """Ни одна английская строка не содержит кириллицы — иначе озвучка сломается."""
    for key, value in CATALOGS["en"].items():
        assert not any("\u0430" <= ch.lower() <= "\u044f" for ch in value), key
