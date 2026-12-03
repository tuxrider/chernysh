"""Тесты нарезки на предложения (ТЗ §8.1, §14).

Кейсы табличные: правило из ТЗ ↔ вход стрима ↔ ожидаемые куски. Отдельно
проверяется потоковый режим — дельты приходят посреди слова и посреди знака
препинания, а не целиком предложениями.
"""

from __future__ import annotations

import pytest

from chernysh.a11y.chunker import (
    MIN_FORCE_CHUNK,
    Chunker,
    ChunkerRules,
    is_abbreviation,
    is_decimal,
    split_sentences,
)

WORDS = "Слово " * 40  # 240 символов — длиннее порога 160 (ТЗ §8.1)


class FakeClock:
    """Часы, которые тест двигает вручную (ТЗ §14 «таймер подменяется»)."""

    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("", [], id="пусто"),
        pytest.param("Привет. ", ["Привет."], id="точка и пробел"),
        pytest.param("Привет. Как дела?", ["Привет.", "Как дела?"], id="два предложения"),
        pytest.param("Что дальше?!", ["Что дальше?!"], id="серия знаков — один кусок"),
        pytest.param("Ура… всё", ["Ура…", "всё"], id="многоточие"),
        pytest.param("Первая\nвторая", ["Первая", "вторая"], id="перевод строки — граница"),
        pytest.param("Раз,\nдва,\nтри", ["Раз,", "два,", "три"], id="каждая строка отдельно"),
    ],
)
def test_boundaries(text: str, expected: list[str]) -> None:
    """Точка с пробелом и перевод строки — границы, остальные знаки нет (ТЗ §8.1)."""
    assert split_sentences(text, final=True)[0] == expected


def test_without_boundary_nothing_is_emitted() -> None:
    """Кусок без границы остаётся в буфере — он выйдет на flush (ТЗ §8.1)."""
    assert split_sentences("Привет") == ([], "Привет")


@pytest.mark.parametrize(
    "text",
    [
        "Мы в г. Сочи",
        "Это и т.д. продолжим",
        "Товар руб. 200",
        "См. рис. 4 далее",
    ],
)
def test_abbreviation_does_not_cut(text: str) -> None:
    """Сокращения (ТЗ §8.1): точка внутри них предложение не заканчивает."""
    pieces, rest = split_sentences(f"{text} ")
    assert pieces == []
    assert rest.strip() == text  # буфер хранит текст стрима без потерь


@pytest.mark.parametrize(
    ("text", "dot"),
    [
        pytest.param("Мы в г. Сочи", 6, id="город"),
        pytest.param("и т.д. готово", 5, id="так далее"),
        pytest.param("см. рис. 4", 7, id="смотри рисунок"),
    ],
)
def test_is_abbreviation(text: str, dot: int) -> None:
    """Токен перед точкой есть в списке сокращений (ТЗ §8.1)."""
    assert is_abbreviation(text, dot, ChunkerRules())


@pytest.mark.parametrize(
    ("text", "dot"),
    [
        pytest.param("число 3.14 тут", 7, id="десятичная"),
        pytest.param("версия 1.2.3 вышла", 8, id="адрес вида 1.2.3"),
    ],
)
def test_is_decimal(text: str, dot: int) -> None:
    """Точка между цифрами — не граница (ТЗ §8.1)."""
    assert is_decimal(text, dot)


def test_not_every_dot_after_a_digit_is_decimal() -> None:
    """Точка в конце числа перед пробелом — обычная граница предложения."""
    assert not is_decimal("pi = 3.14. Итого", 9)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("pi = 3.14. Итого", ["pi = 3.14.", "Итого"], id="десятичная, потом граница"),
        pytest.param("хост 1.2.3.4 готов", ["хост 1.2.3.4 готов"], id="ip целиком"),
    ],
)
def test_decimals_are_not_split(text: str, expected: list[str]) -> None:
    """Числа не рвутся, но предложение после них всё равно отсекается."""
    assert split_sentences(f"{text} ", final=True)[0] == expected


def test_abbreviation_does_not_cancel_the_real_boundary() -> None:
    """Сокращение в середине не мешает границе в конце предложения."""
    pieces, _ = split_sentences("Мы в г. Сочи. Привет.", final=True)
    assert pieces == ["Мы в г. Сочи.", "Привет."]


def test_long_run_is_cut_on_a_soft_break() -> None:
    """Длина ≥ 160 — режем по последней запятой или пробелу (ТЗ §8.1)."""
    pieces, rest = split_sentences(WORDS)
    assert pieces == ["Слово " * 25 + "Слово"]
    assert len(pieces[0]) <= ChunkerRules().max_len
    assert len(pieces[0]) >= MIN_FORCE_CHUNK
    assert rest == "Слово " * 14


def test_long_run_without_soft_break_is_cut_by_force() -> None:
    """Без пробелов и запятых режем жёстко по порогу, а не в бесконечность."""
    pieces, rest = split_sentences("А" * 400)
    assert pieces == ["А" * 160, "А" * 160]
    assert rest == "А" * 80


def test_comma_is_preferred_over_space() -> None:
    """Режем по последней запятой/пробелу, то есть по самой правой границе (ТЗ §8.1)."""
    text = "x" * 100 + " " + "y" * 50 + "," + "z" * 20
    pieces, rest = split_sentences(text)
    assert pieces[0].endswith(",")
    assert pieces[0] + rest == text
    assert len(pieces[0]) == 152


def test_code_block_is_never_split() -> None:
    """Блок ```` ``` ```` уходит одним куском: точки и переносы внутри — не границы (ТЗ §8.1)."""
    code = "print(1)\nx = 3.14\nif a:\n    b = 2\n"
    text = f"Вот код:\n```python\n{code}```\nДальше. Продолжение."
    pieces, rest = split_sentences(text, final=True)
    assert pieces[0] == "Вот код:"
    assert pieces[1] == f"```python\n{code}```"
    assert pieces[2:] == ["Дальше.", "Продолжение."]
    assert rest == ""


def test_unclosed_code_block_is_not_cut_line_by_line() -> None:
    """Незакрытый блок внутри стрима не режется; на flush выходит одним куском."""
    text = "```python\nprint(1)\nx = 2\n"
    assert split_sentences(text) == ([], text)
    assert split_sentences(text, final=True) == ([text.strip()], "")


def test_tilde_fence_is_a_code_block_too() -> None:
    """``~~~`` — тоже блок кода, правила одинаковые (ТЗ §8.1)."""
    pieces, _ = split_sentences("~~~\na. b\nc. d\n~~~\nготово", final=True)
    assert pieces == ["~~~\na. b\nc. d\n~~~", "готово"]


def test_inline_code_does_not_cut() -> None:
    """Точки внутри ``inline code`` — не граница (ТЗ §8.1)."""
    text = "вызов `main(3.14).run()` вернул 2, ок"
    assert split_sentences(text) == ([], text)


def test_boundary_after_inline_code_still_works() -> None:
    """Закрыли `код` — и обычное правило границы снова действует."""
    pieces, _ = split_sentences("см. `cmd`. Дальше", final=True)
    assert pieces == ["см. `cmd`.", "Дальше"]


def test_stray_backtick_does_not_stall_the_stream() -> None:
    """Одна незакрытая ` не глушит ответ: span умирает на переводе строки (ТЗ §8.1)."""
    text = "команда `git status\nПолучилось. Дальше"
    pieces, rest = split_sentences(text, final=True)
    assert pieces == ["команда `git status", "Получилось.", "Дальше"]
    assert rest == ""

    chunker = Chunker()
    assert chunker.push("команда `git status\nПолучилось.") == ["команда `git status"]
    assert not chunker.in_code
    assert chunker.push(" Продолжение") == ["Получилось."]


class TestChunkerStream:
    """Потоковый режим: дельты рвут текст посреди слова и знаков (ТЗ §8.1)."""

    def test_deltas_split_across_words(self) -> None:
        chunker = Chunker()
        assert chunker.push("При") == []
        assert chunker.push("вет.") == []  # пробел после точки ещё не пришёл
        assert chunker.push(" Как де") == ["Привет."]
        assert chunker.push("ла?") == []
        assert chunker.flush() == ["Как дела?"]

    def test_decimal_split_across_two_deltas(self) -> None:
        """«3.» и «14» в разных дельтах: граница после точки запрещена явно (ТЗ §8.1)."""
        chunker = Chunker()
        assert chunker.push("число 3.") == []
        assert chunker.push("14. конец.") == ["число 3.14."]
        assert chunker.flush() == ["конец."]
        assert chunker.pending == ""

    def test_flush_emits_the_tail(self) -> None:
        chunker = Chunker()
        assert chunker.push("Первое. Второе без точки") == ["Первое."]
        assert chunker.flush() == ["Второе без точки"]
        assert chunker.pending == ""

    def test_pause_longer_than_half_a_second_flushes(self) -> None:
        """Пауза стрима ≥ 500 мс — граница (ТЗ §8.1)."""
        clock = FakeClock()
        chunker = Chunker(clock=clock)
        assert chunker.push("Хвост без точки") == []
        clock.advance(0.4)
        assert chunker.expire() == []
        clock.advance(0.15)
        assert chunker.expire() == ["Хвост без точки"]
        assert chunker.expire() == []

    def test_activity_resets_the_pause_timer(self) -> None:
        clock = FakeClock()
        chunker = Chunker(clock=clock)
        chunker.push("А")
        clock.advance(0.4)
        chunker.push("Б")
        clock.advance(0.4)
        assert chunker.expire() == []
        clock.advance(0.2)
        assert chunker.expire() == ["АБ"]

    def test_pending_and_in_code(self) -> None:
        chunker = Chunker()
        assert chunker.push("текст без границы") == []
        assert chunker.pending == "текст без границы"
        assert not chunker.in_code
        chunker.flush()
        chunker.push("```py\nprint(1)\n")
        assert chunker.in_code
        chunker.push("```\n")
        assert not chunker.in_code

    def test_empty_push_is_harmless(self) -> None:
        chunker = Chunker()
        assert chunker.push("") == []
        assert chunker.flush() == []

    def test_stream_equals_whole_text(self) -> None:
        """Нарезка по посимвольным дельтам совпадает с нарезкой всего текста сразу."""
        text = "Мы в г. Сочи. pi = 3.14. Вот код:\n```py\nx = 1.2\n```\nГотово!"
        whole = split_sentences(text, final=True)[0]
        chunker = Chunker()
        streamed: list[str] = []
        for char in text:
            streamed += chunker.push(char)
        streamed += chunker.flush()
        assert streamed == whole
