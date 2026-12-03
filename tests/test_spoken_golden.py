"""Golden-строки речи: сравнение буквально (ТЗ §8.2, §8, п. 4, §4.4).

Тест помечен ``golden``: он сверяет формулировки, а не поведение. Любая правка
текста должна идти вместе с правкой ТЗ (ТЗ §17.11).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from chernysh.a11y.announce import LOW_IDLE_S, Announcer, EventSpeaker
from chernysh.a11y.backends.log import LogBackend
from chernysh.a11y.chunker import split_sentences
from chernysh.a11y.speakable import speakable
from chernysh.core.events import Event
from chernysh.core.export import render
from chernysh.core.session import Entry, Session, Sessions
from chernysh.i18n import CATALOGS, Translator, num_words, translator
from tests.helpers import FakeClock

FORBIDDEN = ("**", "`", "#", "|", "→", "•", "%20", "http%3A")

pytestmark = pytest.mark.golden


@pytest.mark.parametrize(
    ("key", "params", "expected"),
    [
        ("speech.request_sending", {}, "Отправляю запрос."),
        ("speech.cancelled", {}, "Остановлено."),
        ("speech.denied", {}, "Действие отменено."),
        ("error.auth.spoken", {}, "Ключ доступа не принят. Проверьте ключ в настройках."),
        ("error.forbidden.spoken", {}, "Нет доступа к модели. Проверьте тариф."),
        ("error.quota.spoken", {}, "Закончилась квота провайдера."),
        (
            "error.model_unavailable.spoken",
            {},
            "Модель недоступна. Выберите другую, клавиша F4.",
        ),
        (
            "error.too_big.spoken",
            {},
            "Запрос слишком большой или неверный. Сократите текст или разбейте его на части.",
        ),
        (
            "error.rate_limit.spoken",
            {"n": 12},
            "Превышен лимит запросов. Повторю через 12 секунд.",
        ),
        (
            "error.server.spoken",
            {"n": 2, "total": 3},
            "Сервис недоступен. Повторяю, попытка 2 из 3.",
        ),
        ("error.network.spoken", {}, "Нет связи с сервером. Проверьте подключение."),
        ("error.blocked.spoken", {}, "Ответ заблокирован фильтром провайдера."),
        (
            "cap.degraded.tools",
            {},
            "Модель не поддерживает инструменты. Работаю в режиме диалога.",
        ),
        ("cap.degraded.stream", {}, "Модель отвечает целиком, придётся подождать."),
    ],
    ids=[
        "sending",
        "cancelled",
        "denied",
        "auth",
        "forbidden",
        "quota",
        "model",
        "too-big",
        "rate-limit",
        "server",
        "network",
        "blocked",
        "degrade-tools",
        "degrade-stream",
    ],
)
def test_golden_phrase_is_literal(
    tr: Translator, key: str, params: dict[str, int], expected: str
) -> None:
    # Act
    spoken = tr.t(key, **params)

    # Assert
    assert spoken == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1, "Ответ готов. Одно предложение."),
        (2, "Ответ готов. Два предложения."),
        (5, "Ответ готов. Пять предложений."),
        (20, "Ответ готов. Двадцать предложений."),
        (21, "Ответ готов. 21 предложение."),
    ],
)
def test_speech_done_counts_sentences_in_words(tr: Translator, value: int, expected: str) -> None:
    # Act: ядро кладёт цифру, а речь согласует числительное и падеж (ТЗ §8.2)
    spoken = tr.t("speech.done", count=tr.count("unit.sentence", value, capitalize=True))

    # Assert: golden-строка из §8.2 — это строка каталога плюс форма единицы
    assert spoken == expected


def test_speech_tool_step_is_numbered(tr: Translator) -> None:
    # Act
    spoken = tr.t("speech.tool_step", step=2, action="Читаю файл README.md.")

    # Assert
    assert spoken == "Шаг 2. Читаю файл README.md."


def test_speech_approval_text_offers_three_choices(tr: Translator) -> None:
    # Act (§7: подтверждение обязано предлагать «объясни»)
    spoken = tr.t(
        "speech.approval",
        title="Изменить файл src/app.py",
        detail="добавлено 3 строки, удалено 1",
    )

    # Assert
    assert spoken == (
        "Требуется подтверждение. Изменить файл src/app.py: добавлено 3 строки, "
        "удалено 1. Да, нет или объясни."
    )


def test_speech_panel_summary_counts_steps(tr: Translator) -> None:
    # Arrange: сводку панели собирает ядро, числа — словами (§8.2)
    summary = f"{num_words(12, capitalize=True)} шагов"

    # Act
    spoken = tr.t("speech.panel_summary", pane="Ход работы", summary=summary)

    # Assert
    assert spoken == "Панель Ход работы. Двенадцать шагов"


def test_speech_panel_empty(tr: Translator) -> None:
    # Act
    spoken = tr.t("speech.panel_empty", pane="Ход работы")

    # Assert
    assert spoken == "Панель Ход работы пуста."


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0, "ноль"), (5, "пять"), (12, "двенадцать"), (20, "двадцать"), (34, "34")],
    ids=["zero", "five", "twelve", "twenty", "beyond-twenty"],
)
def test_numbers_are_spelled_up_to_twenty(value: int, expected: str) -> None:
    # Act / Assert (§8.2: словами до 20, дальше цифрами)
    assert num_words(value) == expected


def test_capitalized_number_starts_a_sentence() -> None:
    # Act / Assert: «Пять предложений.» — число в начале предложения
    assert num_words(5, capitalize=True) == "Пять"


def test_numbers_above_twenty_stay_digits() -> None:
    # Act / Assert
    assert num_words(137) == "137"


@pytest.mark.parametrize("locale", sorted(CATALOGS))
def test_spoken_strings_have_no_markdown_junk(locale: str) -> None:
    # Arrange (§8, п. 4: речь не содержит оформления, которое скринридер читает как мусор)
    tr = translator(locale)

    # Act / Assert
    dirty = [key for key, text in tr.catalog().items() if any(mark in text for mark in FORBIDDEN)]
    assert dirty == []


@pytest.mark.parametrize("key", ["error.auth.spoken", "doctor.ca_missing"])
def test_english_strings_exist_for_spoken_lines(key: str) -> None:
    """§17.5: английская локаль обязана покрыть каждую реплику (проверка в
    :mod:`tests.test_i18n`); здесь — что она действительно переводит."""
    # Act
    spoken = translator("en").t(key)

    # Assert: служебный ключ показан не бывает
    assert key in CATALOGS["en"]
    assert spoken != key
    assert spoken != CATALOGS["ru"][key]


def test_missing_english_string_falls_back_to_russian(monkeypatch: pytest.MonkeyPatch) -> None:
    """Дырка в en не должна быть видна пользователю: звучит русский (§1)."""
    # Arrange: ключ есть только в русском каталоге
    monkeypatch.setitem(CATALOGS["ru"], "test.ru-only", "Только по-русски.")

    # Act
    spoken = translator("en").t("test.ru-only")

    # Assert
    assert "test.ru-only" not in CATALOGS["en"]
    assert spoken == "Только по-русски."


def test_unknown_locale_falls_back_to_default() -> None:
    # Act / Assert
    assert translator("xx").locale == "ru"


def test_unknown_key_is_returned_as_is() -> None:
    # Act / Assert: это сигнал разработчику, а не строка пользователю (§17.6)
    assert translator("ru").t("cli.нет-такого-ключа") == "cli.нет-такого-ключа"


# --- §8.2 глазами (ушами) бэкенда «журнал»: ТЗ §14 --------------------------


def spoken(tmp_path: Path, events: list[Event], **overrides: Any) -> list[str]:
    """Что прозвучало: события → EventSpeaker → очередь → журнал без меток времени.

    Бэкенд `log` — тот же канал, что слушает приёмка П‑1, поэтому строки
    сравниваются буквально, а не «по смыслу». Часы подменные: реплика `low`
    звучит только после простоя (§8 правило 1), а ждать 700 мс в тесте нельзя.
    """
    backend = LogBackend(tmp_path / "speech.log")
    clock = FakeClock()
    announcer = Announcer(backend, tr=translator("ru"), clock=clock, auto_drain=False, **overrides)
    talker = EventSpeaker(announcer)
    clock.advance(LOW_IDLE_S + 0.1)
    for event in events:
        talker.submit(event)
    announcer.drain()
    return [_text_of(line) for line in backend.lines() if _text_of(line)]


def _text_of(line: str) -> str:
    """Текст реплики из строки «Stamp флаг текст»; флаг «!» и «-» не трогает."""
    parts = line.split(" ", 2)
    return parts[2].strip() if len(parts) == 3 else ""


def spoken_of(backend: LogBackend) -> list[str]:
    """Реплики уже записанного журнала — без меток времени и без флага сброса."""
    return [_text_of(line) for line in backend.lines() if _text_of(line)]


ROWS_8_2: list[tuple[str, list[Event], str, dict[str, Any]]] = [
    (
        "start",
        [Event(type="status", payload={"state": "connecting"})],
        "Отправляю запрос.",
        {},
    ),
    (
        "first-tool-step",
        [
            Event(
                type="tool_call",
                payload={"name": "read_file", "args": {"path": "README.md"}, "step": 2},
            )
        ],
        "Шаг 2. Читаю файл README.md.",
        {"verbosity": "detailed", "source": "trace"},
    ),
    (
        "ready",
        [Event(type="done", payload={"sentences": 5, "finish_reason": "stop"})],
        "Ответ готов. Пять предложений.",
        {},
    ),
    (
        "cancel",
        [Event(type="status", payload={"state": "cancelled"})],
        "Остановлено.",
        {},
    ),
    (
        "approval",
        [
            Event(
                type="approval_request",
                payload={
                    "title": "Изменить файл src/app.py",
                    "detail": "добавлено 3 строки, удалено 1",
                },
            )
        ],
        "Требуется подтверждение. Изменить файл src/app.py: добавлено 3 строки, удалено 1. "
        "Да, нет или объясни.",
        {},
    ),
    (
        "refusal",
        [Event(type="approval_result", payload={"decision": "no"})],
        "Действие отменено.",
        {},
    ),
    (
        "rate-limit",
        [Event(type="error", payload={"code": "rate_limit", "retry_in": 12})],
        "Превышен лимит запросов. Повторю через 12 секунд.",
        {},
    ),
]


@pytest.mark.parametrize(
    ("case", "events", "expected", "options"),
    ROWS_8_2,
    ids=[row[0] for row in ROWS_8_2],
)
def test_spoken_log_reproduces_row_8_2(
    tmp_path: Path, case: str, events: list[Event], expected: str, options: dict[str, Any]
) -> None:
    # Act
    heard = spoken(tmp_path, events, **options)

    # Assert: ровно одна реплика, буква в букву (§8.2)
    assert heard == [expected], case


@pytest.mark.parametrize(
    ("case", "events", "expected", "options"),
    ROWS_8_2,
    ids=[row[0] for row in ROWS_8_2],
)
def test_spoken_log_is_clean_of_markdown(
    tmp_path: Path, case: str, events: list[Event], expected: str, options: dict[str, Any]
) -> None:
    # Act
    heard = spoken(tmp_path, events, **options)

    # Assert (§8, п. 4: в речи нет оформления, которое скринридер читает как мусор)
    assert heard
    assert [line for line in heard if any(mark in line for mark in FORBIDDEN)] == []


def test_tool_step_is_silent_below_detailed(tmp_path: Path) -> None:
    # Act: §8.2 — шаг инструмента звучит только на «подробно»
    normal = spoken(tmp_path, [Event(type="tool_call", payload={"name": "read_file", "step": 2})])
    brief = spoken(
        tmp_path / "b",
        [Event(type="tool_call", payload={"name": "read_file", "step": 2})],
        verbosity="brief",
    )

    # Assert
    assert normal == []
    assert brief == []


def test_answer_source_ignores_trace_pane(tmp_path: Path) -> None:
    # Act: источник «ответ» (F7) не должен говорить то, что лежит в «ходе работы»
    heard = spoken(
        tmp_path,
        [Event(type="tool_call", payload={"name": "search", "args": {"query": "tz"}, "step": 1})],
        verbosity="detailed",
    )

    # Assert
    assert heard == []


def test_events_that_must_stay_silent(tmp_path: Path) -> None:
    # Act: §3 — дельты, рассуждения, результаты инструментов и usage в речь не идут
    heard = spoken(
        tmp_path,
        [
            Event(type="delta", payload={"text": "привет"}),
            Event(type="reasoning", payload={"text": "думаю"}),
            Event(type="tool_result", payload={"name": "search", "ok": True}),
            Event(type="usage", payload={"tokens": 120}),
            Event(type="status", payload={"state": "generating"}),
            Event(type="status", payload={"state": "idle"}),
        ],
    )

    # Assert
    assert heard == []


# --- П‑1 автоматом: шаги 1–4, 8–10 (ТЗ §13; критерий фазы Ф1 в §16) ---------

ANSWER = (
    "Готово. Файл src/app.py изменён: добавлено 3 строки, удалено 1. "
    "Перезапусти сервис, потом посмотри логи."
)
CODE_AND_TABLE = (
    "Вот пример:\n```python\nkey = 'sk-SECRET123'\n```\n"
    "| файл | строк |\n|---|---|\n| app.py | 3 |\n"
)


def test_p1_step1_first_run_hint_reaches_the_voice(tmp_path: Path) -> None:
    # Arrange: той же строкой чат здоровается при старте (§9 «chat.hello»)
    hint = translator("ru").t("chat.hello", name="gigachat", model="GigaChat")

    # Act
    heard = spoken(
        tmp_path,
        [Event(type="sentence", payload={"text": hint, "index": 1})],
        source="answer",
    )

    # Assert: реплика прошла через канал речи и не содержит знаков разметки (§8, п. 4)
    assert heard == [speakable(hint).text]
    assert not any(mark in heard[0] for mark in FORBIDDEN)


def test_p1_step2_whole_answer_is_heard_in_order(tmp_path: Path) -> None:
    # Arrange: стрим нарезан чанкером ровно так, как его видит ядро (§8.1)
    sentences, _rest = split_sentences(ANSWER, final=True)

    # Act
    heard = spoken(
        tmp_path,
        [
            Event(type="sentence", payload={"text": part, "index": n})
            for n, part in enumerate(sentences, 1)
        ],
    )

    # Assert: от начала до конца, по порядку, ни одного предложения не потеряно
    assert len(sentences) >= 2
    assert heard == [speakable(part).text for part in sentences]


def test_p1_step3_repeat_and_stop(tmp_path: Path) -> None:
    # Arrange: одна произнесённая реплика
    clock = FakeClock()
    backend = LogBackend(tmp_path / "speech.log")
    ann = Announcer(backend, tr=translator("ru"), clock=clock, auto_drain=False)
    clock.advance(LOW_IDLE_S + 0.1)
    ann.announce("Первое предложение.")
    ann.drain()

    # Act / Assert: F2 повторяет последнее предложение (§9)
    assert ann.repeat() is True
    assert spoken_of(backend) == ["Первое предложение."] * 2

    # Act: Esc — очередь пуста, звучащее сброшено (§8 правило 3)
    ann.announce("Второе.")
    ann.announce("Третье.")
    assert ann.cancel() == 2

    # Assert: ни «Второе.», ни «Третье.» не прозвучали; в журнале стоит метка сброса
    assert spoken_of(backend) == ["Первое предложение."] * 2
    assert backend.lines()[-1].endswith(" -")


def test_p1_step4_two_panes_never_speak_at_once(tmp_path: Path) -> None:
    # Arrange: события обеих панелей — реплика диалога и шаг инструмента
    clock = FakeClock()
    backend = LogBackend(tmp_path / "speech.log")
    ann = Announcer(
        backend, tr=translator("ru"), clock=clock, auto_drain=False, verbosity="detailed"
    )
    talker = EventSpeaker(ann)
    events = [
        Event(type="sentence", payload={"text": "Ответ готов.", "index": 1}),
        Event(
            type="tool_call",
            payload={"name": "read_file", "args": {"path": "app.py"}, "step": 1},
        ),
    ]
    clock.advance(LOW_IDLE_S + 0.1)

    # Act / Assert: источник «ответ» (F7 по умолчанию) — говорит только диалог
    assert ann.source == "answer"
    for event in events:
        talker.submit(event)
    ann.drain()
    assert spoken_of(backend) == ["Ответ готов."]

    # Act: источник «ход работы» — реплика диалога молчит, шаг слышен. Часы
    # отматываются заново: шаг инструмента — приоритет `low` (§8 правило 1).
    assert ann.cycle_source() == "trace"
    clock.advance(LOW_IDLE_S + 0.1)
    for event in events:
        talker.submit(event)
    ann.drain()
    assert spoken_of(backend) == ["Ответ готов.", "Шаг 1. Читаю файл app.py."]

    # Act: «выкл» не произносит ничего
    assert ann.cycle_source() == "off"
    assert ann.announce("Молчание.") is False
    ann.drain()
    assert spoken_of(backend) == ["Ответ готов.", "Шаг 1. Читаю файл app.py."]


def test_p1_step8_token_refresh_is_silent(tmp_path: Path) -> None:
    # Act: ход, внутри которого провайдер тихо обновил токен (§4.2). Сам refresh
    # и отсутствие его в заголовках проверяет tests/test_gigachat.py; сюда
    # приходят только события ядра — речь обязана молчать (ТЗ §8.2, шаг 8).
    heard = spoken(
        tmp_path,
        [
            Event(type="status", payload={"state": "generating"}),
            Event(type="delta", payload={"text": "ча"}),
            Event(type="usage", payload={"total": 940}),
        ],
    )

    # Assert
    assert heard == []


def test_p1_step9_export_text_is_speakable(tmp_path: Path) -> None:
    # Arrange: выгруженный диалог с кодом и таблицей (§6.3, §7)
    session = Session(id="s1", title="Диалог", model="GigaChat")
    body = render(
        session,
        [
            Entry(id=1, session_id="s1", role="user", content="Покажи пример"),
            Entry(id=2, session_id="s1", role="assistant", content=CODE_AND_TABLE),
        ],
        "txt",
        "ru",
    )

    # Act: текст выгрузки озвучен через тот же канал, что и ответ (§8)
    heard = spoken(tmp_path, [Event(type="sentence", payload={"text": body, "index": 1})])

    # Assert: ни разметки, ни секретов (§8, п. 4); код и таблица заменены словами
    joined = " ".join(heard)
    assert not any(mark in joined for mark in FORBIDDEN)
    assert "ключ" not in joined.lower() and "SECRET" not in joined


def test_p1_step10_history_survives_restart(tmp_path: Path) -> None:
    # Arrange: ответ записан в базу одним процессом
    db = tmp_path / "data.db"
    store = Sessions(db, kept=0)
    sid = store.create("Диалог")
    store.append(sid, "user", "Сделай")
    store.append(sid, "assistant", ANSWER)
    store.close()

    # Act: «перезапуск» — тот же файл, последний ответ озвучиван заново (§13 шаг 10)
    reopened = Sessions(db)
    last = reopened.last(sid, "assistant")
    assert last is not None
    sentences, _rest = split_sentences(last.content, final=True)
    heard = spoken(
        tmp_path,
        [
            Event(type="sentence", payload={"text": part, "index": n})
            for n, part in enumerate(sentences, 1)
        ],
    )
    reopened.close()

    # Assert: то же самое, что пользователь слышал до перезапуска
    assert heard == [speakable(part).text for part in sentences]
