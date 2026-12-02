"""Golden-строки речи: сравнение буквально (ТЗ §8.2, §8.4, §4.4).

Тест помечен ``golden``: он сверяет формулировки, а не поведение. Любая правка
текста должна идти вместе с правкой ТЗ (ТЗ §17.11).
"""

from __future__ import annotations

import pytest

from chernysh.i18n import CATALOGS, Translator, num_words, translator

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


def test_speech_done_counts_sentences_in_words(tr: Translator) -> None:
    # Act: ядро кладёт цифру, речь произносит слово (ТЗ §8.2 — «Пять предложений.»)
    spoken = tr.t("speech.done", count=num_words(5, capitalize=True))

    # Assert
    assert spoken == "Ответ готов. Пять предложений."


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
    [(0, "ноль"), (5, "пять"), (12, "двенадцать"), (20, "двадцать"), (34, "тридцать четыре")],
    ids=["zero", "five", "twelve", "twenty", "thirty-four"],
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
    # Arrange (§8.4: речь не содержит оформления, которое скринридер читает как мусор)
    tr = translator(locale)

    # Act / Assert
    dirty = [key for key, text in tr.catalog().items() if any(mark in text for mark in FORBIDDEN)]
    assert dirty == []


@pytest.mark.parametrize(
    ("key", "in_english"),
    [
        ("error.auth.spoken", True),
        ("cap.degraded.json_schema", False),
        ("doctor.ca_missing", False),
    ],
    ids=["in-en", "ru-only-degrade", "ru-only-doctor"],
)
def test_missing_english_string_falls_back_to_russian(key: str, in_english: bool) -> None:
    # Act
    spoken = translator("en").t(key)

    # Assert: en — задел (§1); служебный ключ показан не бывает
    assert (key in CATALOGS["en"]) is in_english
    assert spoken != key
    if not in_english:
        assert spoken == CATALOGS["ru"][key]


def test_unknown_locale_falls_back_to_default() -> None:
    # Act / Assert
    assert translator("xx").locale == "ru"


def test_unknown_key_is_returned_as_is() -> None:
    # Act / Assert: это сигнал разработчику, а не строка пользователю (§17.6)
    assert translator("ru").t("cli.нет-такого-ключа") == "cli.нет-такого-ключа"
