"""ТЗ §8 правила 4–6: нормализация текста для канала речи.

Покрывает удаление разметки (§8, п. 4), пути/идентификаторы/даты/сокращения (§8, п. 5)
и вставки про код и таблицы (§8, п. 6). Числа модуль не трогает — golden §8.2
говорит цифрами («Шаг 2.»), словами их даёт ``i18n`` (см. test_i18n.py).
"""

from __future__ import annotations

import pytest

from chernysh.a11y.speakable import (
    HEX_MIN_LEN,
    SkippedBlock,
    Speakable,
    expand_abbreviations,
    notice,
    read_dates,
    read_identifiers,
    read_paths,
    speakable,
    strip_markup,
)
from chernysh.i18n import translator

FENCE = "```"


def test_golden_bold_arrow_inline_code() -> None:
    """§8, п. 4: «**Готово** → файл `src/app.py`» произносится без знаков."""
    assert speakable("**Готово** → файл `src/app.py`").text == "Готово стрелка файл src/app.py"


def test_headings_quotes_and_rules_are_removed() -> None:
    result = speakable("# Заголовок\n> цитата\n---")
    assert result.text == "Заголовок\nцитата"


def test_list_markers_are_removed_but_words_stay() -> None:
    spoken = speakable("- пункт один\n* пункт два\n• пункт три").text
    assert spoken == "пункт один\nпункт два\nпункт три"


def test_emoji_and_variation_selector_are_gone() -> None:
    result = speakable("Готово ✅ Ждём ⚠️ ответ")
    assert result.text == "Готово Ждём ответ"


def test_inline_link_keeps_its_label() -> None:
    """Ссылка произносится подписью: голый URL в речи — шум (§8, п. 4)."""
    assert speakable("См. [документацию](https://example.com/docs)").text == "Смотри документацию"


def test_escaped_markdown_char_is_kept_as_text() -> None:
    assert speakable("Экранировано \\*звёздочкой\\*").text == "Экранировано звёздочкой"


def test_numbers_stay_digits_because_core_uses_words() -> None:
    """§8.2 golden: «Шаг 2.» — цифры произносит скринридер, модуль их не меняет."""
    assert speakable("Шаг 2. Запустить сервер").text == "Шаг 2. Запустить сервер"


def test_thin_space_in_numbers_survives() -> None:
    """§8, п. 5: «числа с пробелами — как есть»."""
    assert speakable("сумма 1 000 рублей").text == "сумма 1 000 рублей"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "Файл C:\\Users\\kol\\x.txt",
            "Файл C, двоеточие, обратный слэш, Users, обратный слэш, kol, обратный слэш, x.txt",
        ),
        ("/etc/hosts", "слэш, etc, слэш, hosts"),
        ("~/docs/README.md", "тильда, слэш, docs, слэш, README.md"),
    ],
)
def test_absolute_paths_are_dictated(raw: str, expected: str) -> None:
    """§8, п. 5: «C, двоеточие, обратный слэш, Users, …»."""
    assert speakable(raw).text == expected


def test_read_paths_is_public_and_leaves_relative_paths() -> None:
    """Звено может произнести только пути: относительные остаются как в §8.2."""
    assert read_paths("файл src/app.py") == "файл src/app.py"
    assert read_paths("/tmp/x", verbosity="brief") == "x"


def test_relative_path_is_left_as_is() -> None:
    """Относительные пути есть в golden §8.2 — скринридер читает их сам."""
    assert speakable("файл src/app.py открыт").text == "файл src/app.py открыт"


def test_path_separators_all_become_words() -> None:
    result = speakable("C:\\Users\\kol\\docs")
    assert "\\" not in result.text
    assert result.text.count("обратный слэш") == 3


def test_windows_path_in_text_keeps_trailing_punctuation() -> None:
    """Точка в конце предложения не уезжает внутрь пути."""
    assert speakable("Лежит в C:\\a\\b.txt.").text == (
        "Лежит в C, двоеточие, обратный слэш, a, обратный слэш, b.txt."
    )


def test_paths_are_readable_in_english_too() -> None:
    """Слова-разделители берутся из локали, а не из ветвления по языку."""
    spoken = speakable("Файл C:\\a\\b.txt", tr=translator("en")).text
    assert "colon" in spoken and "backslash" in spoken


def test_snake_and_kebab_are_read_as_words() -> None:
    assert speakable("def get_user_name(request_id):").text == "def get user name(request id):"
    assert speakable("read-write-adapter").text == "read write adapter"


def test_read_identifiers_handles_cyrillic_snake() -> None:
    assert read_identifiers("файл мой_отчёт.txt") == "файл мой отчёт.txt"


@pytest.mark.parametrize("mode", ["brief", "normal", "detailed"])
def test_read_identifiers_is_locale_neutral(mode: str) -> None:
    assert read_identifiers("get_user_name", verbosity=mode) == "get user name"


def test_verbosity_brief_reads_only_the_file_name() -> None:
    """§8, п. 5/F8: brief — меньше слов, суть та же."""
    assert speakable("Отчёт в C:\\Users\\kol\\отчёт.pdf", verbosity="brief").text == (
        "Отчёт в отчёт.pdf"
    )


def test_verbosity_detailed_spells_acronyms() -> None:
    """F8 detailed: аббревиатура читается по буквам («P D F»)."""
    assert speakable("Отчёт PDF", verbosity="detailed").text == "Отчёт P D F"
    assert speakable("Отчёт PDF", verbosity="normal").text == "Отчёт PDF"


def test_acronyms_are_not_spelled_in_latin_only_text() -> None:
    """Без кириллицы скринридер и так читает верно — буквы не дробим."""
    assert speakable("README says PDF", verbosity="detailed").text == "README says PDF"


def test_urls_are_decoded_and_not_taken_for_paths() -> None:
    """§8, п. 4: URL-кодировки разворачиваются, а ``s://`` не притворяется диском."""
    result = speakable("См. https://example.com/a%20b?q=1")
    assert result.text == "Смотри https://example.com/a b?q=1"


def test_url_tail_punctuation_is_not_swallowed() -> None:
    assert speakable("ссылка https://a.ru/x, потом код").text == "ссылка https://a.ru/x, потом код"


def test_long_hex_token_becomes_words() -> None:
    """§8, п. 4: хэш непроизносим — вместо него «длинный код»."""
    digest = "8f3a1b2c3d4e5f60718293a4b5c6d7e8"
    result = speakable(f"Хэш: {digest} готов")
    assert digest not in result.text
    assert "длинный код" in result.text


def test_short_hex_stays_because_it_is_readable() -> None:
    token = "0" * (HEX_MIN_LEN - 1)
    assert token in speakable(f"код {token}").text


def test_code_block_is_announced_and_kept_for_repeat() -> None:
    """§8, п. 6: вставка «Фрагмент кода…», тело — в blocks для F9/«да»."""
    text = f"{FENCE}python\nimport sys\nprint(sys.argv)\n{FENCE}"
    result = speakable(text)
    assert result.blocks == (
        SkippedBlock(kind="code", lines=2, text="import sys\nprint(sys.argv)"),
    )
    assert result.text == "Фрагмент кода, две строки. Сказать полностью?"


def test_table_is_announced_and_separator_is_not_counted() -> None:
    text = "| имя | роль |\n| --- | --- |\n| Аня | админ |"
    result = speakable(text)
    assert result.blocks == (SkippedBlock(kind="table", lines=2, text=text),)
    assert result.text == "Таблица, две строки. Сказать полностью?"


def test_golden_three_line_code_notice() -> None:
    spoken = speakable(f"{FENCE}\na\nb\nc\n{FENCE}").text
    assert spoken == "Фрагмент кода, три строки. Сказать полностью?"


def test_notice_uses_locale_forms_and_english_digits() -> None:
    block = SkippedBlock(kind="table", lines=4, text="| a | b |")
    assert notice(block) == "Таблица, четыре строки. Сказать полностью?"
    assert notice(block, tr=translator("en")) == "Table, 4 lines. Read it in full?"


def test_block_text_is_not_normalized_so_it_can_be_shown_as_is() -> None:
    """В ``blocks.text`` остаётся оригинал: `repeat` показывает код целиком."""
    text = f"До\n{FENCE}\nkeep = `this` | that\n{FENCE}\nПосле"
    result = speakable(text)
    assert result.blocks[0].text == "keep = `this` | that"
    assert "`" not in result.text and "|" not in result.text


def test_unclosed_fence_is_still_a_block() -> None:
    result = speakable(f"{FENCE}python\nx = 1\ny = 2")
    assert result.blocks[0].kind == "code" and result.blocks[0].lines == 2


def test_several_blocks_keep_their_order_in_text() -> None:
    """Вставки стоят по порядку чтения; ``blocks`` — по порядку разбора (код, затем таблицы)."""
    text = f"{FENCE}\na\n{FENCE}\nтекст\n| a | b |\n| 1 | 2 |\nи {FENCE}\nc\n{FENCE}"
    result = speakable(text)
    assert [block.kind for block in result.blocks] == ["code", "code", "table"]
    lines = result.text.split("\n")
    assert lines[0].startswith("Фрагмент кода") and "Таблица" in lines[2]


def test_abbreviations_expand_to_words() -> None:
    """§8, п. 5: TTS читает сокращения как написано — раскрываем словами."""
    assert speakable("См. рис. 4 в г. Калуга и т.д.").text == (
        "Смотри рисунок 4 в город Калуга и так далее"
    )


def test_abbreviation_inside_a_word_is_not_expanded() -> None:
    """Раскрывается только отдельное сокращение, а не подстрока слова."""
    assert expand_abbreviations("сравнение двух строк") == "сравнение двух строк"
    assert expand_abbreviations("См. дальше") == "Смотри дальше"


def test_dot_after_abbreviation_does_not_split_a_sentence() -> None:
    """Точка переезжает в слово — чанкер §8.1 не рвёт предложение на «т.д.»."""
    assert "." not in expand_abbreviations("нужны т.д.")


def test_dates_are_spelled_out() -> None:
    assert speakable("Встреча 25.03.2024").text == (
        "Встреча двадцать пятого марта две тысячи двадцать четвёртого"
    )


def test_two_digit_year_is_expanded() -> None:
    assert read_dates("к 25.12.24") == "к двадцать пятого декабря две тысячи двадцать четвёртого"


def test_past_two_digit_year_is_twentieth_century() -> None:
    assert "тысяча девятьсот" in read_dates("01.01.70")


def test_impossible_dates_and_decimals_are_left_alone() -> None:
    """99.99.2024 — не дата, 3.14 — не дата: цифры остаются цифрами."""
    assert speakable("Модель 99.99.2024 дала 3.14").text == "Модель 99.99.2024 дала 3.14"


def test_time_is_not_a_date() -> None:
    assert speakable("в 10:00").text == "в 10:00"


def test_paragraph_breaks_survive_for_the_chunker() -> None:
    """§8.1 режет по ``\\n\\n`` — нормализация пустые строки не съедает."""
    assert speakable("Первый абзац.\n\nВторой абзац.").text == "Первый абзац.\n\nВторой абзац."


def test_empty_input_produces_nothing_to_speak() -> None:
    result = speakable("   \n  \n")
    assert result.is_empty and result.text == ""


def test_code_only_answer_leaves_only_the_notice() -> None:
    result = speakable(f"{FENCE}\nprint(1)\n{FENCE}")
    assert not result.is_empty and result.blocks[0].kind == "code"


def test_str_and_text_are_the_same_string() -> None:
    result = speakable("Готово")
    assert str(result) == result.text == "Готово"
    assert isinstance(result, Speakable)


@pytest.mark.parametrize("locale", ["ru", "en"])
def test_speech_contains_no_forbidden_marks(locale: str) -> None:
    """§8, п. 4 (список FORBIDDEN из test_spoken_golden) — на любом грязном входе."""
    dirty = (
        "# Заголовок\n\n**жирный** и `код`:\n- пункт\n• ещё\n| a | b |\n|---|---|\n| 1 | 2 |\n"
        "~~зачеркнуто~~ <b>html</b> [ссылка](http://x.io/a%20b) ![картинка](p.png) → 🚀\n"
        f"{FENCE}python\nx = 1\n{FENCE}\n"
    )
    spoken = speakable(dirty, tr=translator(locale)).text
    for mark in ("**", "`", "#", "|", "→", "•", "%20", "http%3A"):
        assert mark not in spoken, f"{mark} in {spoken!r}"


def test_normalization_is_idempotent() -> None:
    """Повторный прогон ничего не меняет — речь не «плывёт» между /repeat."""
    once = speakable("**Файл** C:\\a\\b.txt — см. рис. 1").text
    assert speakable(once).text == once


def test_strip_markup_is_public_and_locale_aware() -> None:
    assert strip_markup("**текст**") == "текст"
    assert strip_markup("a → b", tr=translator("en")) == "a arrow b"
