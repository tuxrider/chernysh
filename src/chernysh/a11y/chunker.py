"""Нарезка стрима на предложения (ТЗ §8.1).

Модуль общий для канала речи и web (ТЗ §8.1): печать по предложениям нужна,
чтобы скринридер терминала успевал читать (§11), а web — не переполнял
live-регион (§18). Ядро вызывает его через протокол ``SentenceSplitter`` из
``core/events.py`` и сам модуль не импортирует: правила слоёв ТЗ §2 не допускают
``core → a11y`` (ADR-0008).

Границы по ТЗ §8.1:

* ``.!?…`` + пробел или перевод строки — но не внутри сокращения (список
  ``ABBREVIATIONS``) и не «точка между цифрами» (``3.14``, ``1.2.3``);
* перевод строки;
* длина ≥ 160 символов — режем по последней запятой или пробелу;
* пауза стрима ≥ 500 мс — :meth:`Chunker.expire`.

Внутри ```` ``` ````-блока и внутри ``inline code`` границ нет: блок кода уходит
одним куском (ТЗ §8, п. 6 — в речь целиком он всё равно не пойдёт). Незакрытый
``inline code`` сбрасывается на переводе строки: одна лишняя ` не должна глушить
весь ответ, иначе печать по предложениям (§8.1) встанет до конца стрима.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

#: знаки конца предложения (ТЗ §8.1)
SENTENCE_ENDS = ".!?…"
#: точка в этих сокращениях границу не ставит (ТЗ §8.1); сверяется без конечной точки
ABBREVIATIONS = frozenset({"г", "гг", "т.д", "т.п", "руб", "см", "рис", "др", "ул", "дд"})
#: после знака конца предложения обязана стоять одна из этих вершин
BREAK_AFTER = " \t\n\v\f\r \u00a0\u2028\u2029"
#: что ищем при принудительной резке длинной строки (ТЗ §8.1)
SOFT_BREAKS = ", "
#: маркеры блоков кода и их длина
FENCE_MARKS = ("```", "~~~")
FENCE_LEN = 3
#: «последняя запятая/пробел» ищется не ближе этого числа символов к началу куска,
#: иначе на 161-м символе получаем кусок в один знак
MIN_FORCE_CHUNK = 24


@dataclass(frozen=True, slots=True)
class ChunkerRules:
    """Пороги нарезки; вынесены, чтобы тесты §8.1 собирали кейсы без моков."""

    ends: str = SENTENCE_ENDS
    abbreviations: frozenset[str] = field(default_factory=lambda: ABBREVIATIONS)
    max_len: int = 160
    pause_s: float = 0.5


def _token_at(buffer: str, dot: int) -> str:
    """Слово из букв и точек, заканчивающееся прямо перед позицией ``dot``."""
    start = dot
    while start > 0 and (buffer[start - 1].isalpha() or buffer[start - 1] == "."):
        start -= 1
    return buffer[start:dot]


def is_abbreviation(buffer: str, dot: int, rules: ChunkerRules) -> bool:
    """Точка в ``buffer[dot]`` принадлежит сокращению, а не концу предложения."""
    return _token_at(buffer, dot).rstrip(".").lower() in rules.abbreviations


def is_decimal(buffer: str, dot: int, ends: str = SENTENCE_ENDS) -> bool:
    """Точка между цифрами: «3.14», «1.2.3» (ТЗ §8.1).

    Держит и поток, где число пришло двумя дельтами (``"3."`` + ``"14"``): на
    ``final=False`` граница в конце буфера не ставится вообще, а здесь она
    запрещена явно — как только справа появляется цифра.
    """
    if dot <= 0 or dot + 1 >= len(buffer) or buffer[dot] not in ends:
        return False
    return buffer[dot - 1].isdigit() and buffer[dot + 1].isdigit()


def _ends_run(buffer: str, i: int, ends: str) -> int:
    """Конец серии знаков препинания: «!?» и «…» читаются одной границей."""
    while i + 1 < len(buffer) and buffer[i + 1] in ends:
        i += 1
    return i


def _forced_cut(buffer: str, start: int, i: int, rules: ChunkerRules) -> int | None:
    """Позиция принудительной резки, если кусок длиннее ``max_len`` (ТЗ §8.1)."""
    if i - start < rules.max_len:
        return None
    window = buffer[start : i + 1]
    soft = max(window.rfind(ch) for ch in SOFT_BREAKS)
    if soft >= MIN_FORCE_CHUNK:
        return start + soft + 1
    return start + rules.max_len


@dataclass(slots=True)
class Chunker:
    """Буфер стрима → список предложений.

    Example:
        >>> chunker = Chunker()
        >>> chunker.push("При")
        []
        >>> chunker.push("вет. Как де")
        ['Привет.']
        >>> chunker.push("ла?")
        []
        >>> chunker.flush()
        ['Как дела?']

    Attributes:
        rules: пороги нарезки.
        clock: монотонные часы — подменяются в тестах паузы (ТЗ §8.1).
    """

    rules: ChunkerRules = field(default_factory=ChunkerRules)
    clock: Callable[[], float] = time.monotonic
    _buffer: str = field(default="", repr=False)
    _last_activity: float = field(default=0.0, repr=False)

    def __post_init__(self) -> None:
        self._last_activity = self.clock()

    @property
    def pending(self) -> str:
        """Неозвученный остаток — печатается в конце стрима или при отмене."""
        return self._buffer

    @property
    def in_code(self) -> bool:
        """Буфер сейчас внутри незакрытого ```` ``` ````-блока или ``inline code``."""
        state = _scan(self._buffer, self.rules, final=True)
        return state.in_fence or state.in_inline > 0

    def push(self, text: str) -> list[str]:
        """Добавить дельту стрима; вернуть готовые предложения."""
        if not text:
            return []
        self._buffer += text
        self._last_activity = self.clock()
        sentences, rest = split_sentences(self._buffer, rules=self.rules)
        self._buffer = rest
        return sentences

    def expire(self, *, now: float | None = None) -> list[str]:
        """Сбросить хвост, если стрим молчит дольше ``rules.pause_s`` (ТЗ §8.1)."""
        moment = self.clock() if now is None else now
        if moment - self._last_activity < self.rules.pause_s:
            return []
        return self.flush()

    def flush(self) -> list[str]:
        """Закрыть стрим: остаток становится последним предложением."""
        rest = self._buffer.strip()
        self._buffer = ""
        self._last_activity = self.clock()
        return [rest] if rest else []


def split_sentences(
    buffer: str,
    *,
    rules: ChunkerRules | None = None,
    final: bool = False,
) -> tuple[list[str], str]:
    """Чистая функция нарезки: ``(предложения, остаток)``.

    Args:
        buffer: накопленный текст стрима.
        rules: пороги; по умолчанию :class:`ChunkerRules`.
        final: ``True`` — данных больше не будет (конец стрима, отмена), остаток
            тоже считается предложением.

    Returns:
        Готовые куски и неозвученный хвост буфера.
    """
    cfg = rules or ChunkerRules()
    state = _scan(buffer, cfg, final=final)
    out: list[str] = []
    start = 0
    for cut in state.cuts:
        piece = buffer[start:cut].strip()
        if piece:
            out.append(piece)
        start = cut
    rest = buffer[start:].lstrip(" \t")
    if final:
        tail = rest.strip()
        if tail:
            out.append(tail)
        rest = ""
    return out, rest


@dataclass(slots=True)
class _State:
    """Результат прохода сканера: где резать и чем закончился буфер."""

    cuts: list[int] = field(default_factory=list)
    in_fence: bool = False
    in_inline: int = 0


def _scan(buffer: str, rules: ChunkerRules, *, final: bool) -> _State:
    """Пройти буфер один раз, собирая правые границы кусков.

    ``cuts`` — индексы, по которым ``buffer[:cut]`` и есть предложение.
    """
    state = _State()
    i = 0
    n = len(buffer)
    line_start = True
    fence = False
    inline = 0
    chunk_start = 0
    while i < n:
        char = buffer[i]
        if line_start and buffer[i : i + FENCE_LEN] in FENCE_MARKS:
            closing = fence
            fence = not fence
            i = _skip_line(buffer, i)
            if closing:
                # закрывающая строка найдена: весь блок кода — один кусок (ТЗ §8, п. 6)
                state.cuts.append(i)
                chunk_start = i
            line_start = True
            continue
        if fence:
            # внутри ```` ``` ````-блока границ нет: ни точек, ни переводов строк
            line_start = char == "\n"
            i += 1
            continue
        if char == "`":
            run = _backtick_run(buffer, i)
            if inline == 0:
                inline = run
            elif inline == run:
                inline = 0
            i += run
            line_start = False
            continue
        if inline > 0 and char == "\n":
            # незакрытая ` умирает на переводе строки, чтобы не глушить стрим
            inline = 0
            state.cuts.append(i)
            chunk_start = i + 1
            line_start = True
            i += 1
            continue
        if inline == 0:
            if char == "\n":
                state.cuts.append(i)
                chunk_start = i + 1
                line_start = True
                i += 1
                continue
            if char in rules.ends:
                i = _ends_run(buffer, i, rules.ends)
                if _is_boundary(buffer, i, rules, final=final):
                    state.cuts.append(i + 1)
                    chunk_start = i + 1
                i += 1
                line_start = False
                continue
            cut = _forced_cut(buffer, chunk_start, i, rules)
            if cut is not None:
                state.cuts.append(cut)
                chunk_start = _skip_soft(buffer, cut)
                i = chunk_start
                line_start = False
                continue
        line_start = char == "\n"
        i += 1
    state.in_fence = fence
    state.in_inline = inline
    return state


def _is_boundary(buffer: str, i: int, rules: ChunkerRules, *, final: bool) -> bool:
    """Можно ли ставить границу после ``buffer[i]`` — последнего знака серии."""
    if i + 1 >= len(buffer):
        return final
    if buffer[i + 1] not in BREAK_AFTER:
        return False
    if is_abbreviation(buffer, i, rules):
        return False
    return not is_decimal(buffer, i, rules.ends)


def _skip_line(buffer: str, i: int) -> int:
    """Индекс переводa строки после ``i`` (или длина, если строка не закончена)."""
    while i < len(buffer) and buffer[i] != "\n":
        i += 1
    return i


def _skip_soft(buffer: str, cut: int) -> int:
    """Пропустить пробелы после принудительной резки, чтобы не плодить пустые куски."""
    while cut < len(buffer) and buffer[cut] in " \t":
        cut += 1
    return cut


def _backtick_run(buffer: str, i: int) -> int:
    """Длина серии бэктиков, начинающейся в ``i``."""
    run = 0
    while i + run < len(buffer) and buffer[i + run] == "`":
        run += 1
    return run


__all__ = [
    "ABBREVIATIONS",
    "BREAK_AFTER",
    "FENCE_LEN",
    "FENCE_MARKS",
    "MIN_FORCE_CHUNK",
    "SENTENCE_ENDS",
    "SOFT_BREAKS",
    "Chunker",
    "ChunkerRules",
    "is_abbreviation",
    "is_decimal",
    "split_sentences",
]
