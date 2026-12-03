"""Очередь речи и бэкенды: приоритеты, barge-in, панель-источник (ТЗ §8 правила 1–3, §3, §14).

Часы подменяются :class:`FakeClock`, бэкенд — :class:`FakeBackend`, поэтому в
прогоне нет ни одного сна и ни одной зависимости от NVDA/SAPI (§14); поток
проверяется ожиданием на :class:`threading.Event`, а не паузой.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from chernysh.a11y.announce import (
    LOW_IDLE_S,
    Announcer,
    EventLike,
    EventSpeaker,
    auto_backends,
    pane_label,
    pick_backend,
)
from chernysh.a11y.backends.base import BackendUnavailable, SpeechSource
from chernysh.a11y.backends.log import LogBackend
from chernysh.core.events import Event
from chernysh.i18n import translator
from tests.helpers import FakeClock, run


@dataclass(slots=True)
class FakeBackend:
    """Бэкенд-список: что сказали, сколько раз заглушали, был ли закрыт."""

    heard: list[str] = field(default_factory=list)
    cancels: int = 0
    interrupts: int = 0
    closed: bool = False
    broken: bool = False

    name = "fake"

    def available(self) -> bool:
        return not self.broken

    def speak(self, text: str, *, interrupt: bool = False) -> None:
        if self.broken:
            raise BackendUnavailable("голоса нет")
        self.heard.append(text)
        self.interrupts += int(interrupt)

    def cancel(self) -> None:
        self.cancels += 1

    def close(self) -> None:
        self.closed = True


def announcer(**overrides: Any) -> tuple[Announcer, FakeBackend, FakeClock]:
    """Диспетчер на подставном бэкенде с ручными часами (очередь сливает тест)."""
    backend: FakeBackend = overrides.pop("backend", FakeBackend())
    clock = FakeClock()
    options: dict[str, Any] = {"clock": clock, "auto_drain": False}
    options.update(overrides)
    return Announcer(backend, **options), backend, clock


def test_normal_replicas_are_spoken_in_order() -> None:
    # Arrange
    ann, backend, _ = announcer()

    # Act
    ann.announce("Первая.")
    ann.announce("Вторая.")
    ann.drain()

    # Assert
    assert backend.heard == ["Первая.", "Вторая."]


def test_urgent_goes_ahead_of_the_queue() -> None:
    # Arrange: §8 правило 1 — urgent не ждёт своей очереди
    ann, backend, _ = announcer()
    ann.announce("Обычная.")
    ann.announce("Отвечай сразу!", priority="urgent")

    # Act
    ann.drain()

    # Assert
    assert backend.heard == ["Отвечай сразу!", "Обычная."]


def test_urgent_lines_keep_their_own_order() -> None:
    # Arrange: две важные реплики подряд (приветствие и подсказка) — не вразнобой
    ann, backend, _ = announcer()
    ann.announce("Профиль local, модель m.", priority="urgent")
    ann.announce("Конфига нет.", priority="urgent")
    ann.announce("Обычная.")

    # Act
    ann.drain()

    # Assert: urgent обгоняют очередь, но между собой идут в порядке появления
    assert backend.heard == ["Профиль local, модель m.", "Конфига нет.", "Обычная."]


def test_urgent_interrupts_current_speech() -> None:
    # Arrange
    ann, backend, _ = announcer()
    ann.announce("Длинный ответ.")
    ann.drain()

    # Act
    ann.announce("Ошибка.", priority="urgent")
    ann.drain()

    # Assert: бэкенд заглушён, реплика помечена как прерывающая
    assert backend.cancels == 1
    assert backend.interrupts == 1
    assert backend.heard == ["Длинный ответ.", "Ошибка."]


def test_low_needs_an_idle_queue() -> None:
    # Arrange: §8 правило 1 — low доживает только до пустого хода 700 мс
    ann, backend, clock = announcer()

    # Act: тишины ещё не было
    spoken = ann.announce("Ищу в файлах.", priority="low")

    # Assert
    assert not spoken and backend.heard == []

    # Act
    clock.advance(LOW_IDLE_S)
    ann.announce("Ищу в файлах.", priority="low")
    ann.drain()

    # Assert
    assert backend.heard == ["Ищу в файлах."]


def test_low_is_dropped_while_queue_is_busy() -> None:
    # Arrange
    ann, backend, clock = announcer()
    clock.advance(LOW_IDLE_S)
    ann.announce("Длинная реплика.")
    ann.drain()
    clock.advance(LOW_IDLE_S)

    # Act: важная реплика уже в очереди — статусная не должна её догонять
    ann.announce("Важное.")
    dropped = ann.announce("Статус.", priority="low")
    ann.drain()

    # Assert
    assert not dropped
    assert backend.heard == ["Длинная реплика.", "Важное."]
    assert ann.dropped == 1


def test_source_filter_drops_events_of_other_panels() -> None:
    # Arrange: §8 правило 2 — источник один, реплики чужой панели молчат
    ann, backend, _ = announcer(source="trace", auto_drain=True)

    # Act
    spoken_answer = ann.announce("Ответ.", pane="answer")
    spoken_dialog = ann.announce("Вопрос.", pane="dialog")
    spoken_trace = ann.announce("Шаг 1.", pane="trace")
    spoken_modal = ann.announce("Требуется подтверждение.", priority="urgent")

    # Assert
    assert not spoken_answer and not spoken_dialog
    assert spoken_trace and spoken_modal
    assert backend.heard == ["Шаг 1.", "Требуется подтверждение."]
    assert ann.dropped == 2


def test_f7_cycles_answer_trace_off() -> None:
    # Arrange: порядок переключения задан §9 буквально
    ann, _, _ = announcer(source="answer")

    # Act / Assert
    assert ann.cycle_source() == "trace"
    assert ann.cycle_source() == "off"
    assert ann.cycle_source() == "answer"


def test_f7_off_mutes_the_whole_queue() -> None:
    # Arrange: «выкл» — третий шаг F7, молчит даже urgent
    ann, backend, _ = announcer(source="off", auto_drain=True)

    # Act
    heard = EventSpeaker(ann).submit(event("error", code="network", spoken="Нет связи."))

    # Assert: фраза по-прежнему сформирована (её печатает CLI), но в речь не ушла
    assert heard == "Нет связи."
    assert backend.heard == []
    assert ann.dropped == 1


def test_f7_label_comes_from_catalog() -> None:
    # Act / Assert: название панели для сводки берётся из локали, не из кода
    assert pane_label("trace") == "Ход работы"
    assert pane_label("trace", tr=translator("en")) == "Work log"


def test_disabled_announcer_is_silent() -> None:
    # Arrange
    ann, backend, _ = announcer()

    # Act
    ann.set_enabled(False)
    spoken = ann.announce("Что-то.")
    ann.drain()

    # Assert
    assert not spoken and backend.heard == []


def test_disabling_cancels_what_is_queued() -> None:
    # Arrange
    ann, backend, _ = announcer()
    ann.announce("Очередь.")

    # Act
    ann.set_enabled(False)

    # Assert
    assert ann.pending == 0
    assert backend.cancels == 1


def test_esc_clears_queue_and_stops_speech() -> None:
    # Arrange
    ann, backend, _ = announcer()
    ann.announce("Первая.")
    ann.announce("Вторая.")

    # Act: §8 правило 3
    dropped = ann.cancel()

    # Assert
    assert dropped == 2
    assert backend.cancels == 1
    assert ann.drain() == 0 and backend.heard == []


def test_markdown_never_reaches_the_backend() -> None:
    # Arrange
    ann, backend, _ = announcer()

    # Act: §8 правило 4 — речь без знаков разметки
    ann.announce("**Готово** в `src/app.py`")
    ann.drain()

    # Assert
    assert backend.heard == ["Готово в src/app.py"]


def test_empty_text_is_not_queued() -> None:
    # Arrange
    ann, _, _ = announcer()

    # Act / Assert
    assert not ann.announce("  \n ")
    assert ann.pending == 0


def test_queue_limit_keeps_the_newest() -> None:
    # Arrange: очередь из двух реплик — «Три.» вытесняет «Раз.»
    ann, backend, _ = announcer(queue_limit=2)
    ann.announce("Раз.")
    ann.announce("Два.")
    ann.announce("Три.")

    # Act
    ann.drain()

    # Assert
    assert backend.heard == ["Два.", "Три."]
    assert ann.dropped == 1


def test_f2_repeats_last_replica() -> None:
    # Arrange
    ann, backend, _ = announcer()
    ann.announce("Ответ.")
    ann.drain()

    # Act
    repeated = ann.repeat()

    # Assert
    assert repeated
    assert backend.heard == ["Ответ.", "Ответ."]


def test_f9_reads_skipped_block_verbatim() -> None:
    # Arrange: код в речи пропускается с уведомлением (§8 правило 6)
    ann, backend, _ = announcer()
    ann.announce("Вот функция:\n```python\ndef f(x):\n    return x\n```")
    ann.drain()

    # Assert
    assert "def f" not in backend.heard[0]
    assert "Сказать полностью" in backend.heard[0]

    # Act
    spoken = ann.repeat_block()

    # Assert: «сказать полностью» отдаёт исходник, а не пересказ
    assert spoken
    assert backend.heard[-1].startswith("def f(x):")


def test_backend_failure_falls_back_to_log(tmp_path: Path) -> None:
    # Arrange: голос умер посреди разговора — речь не должна ронять приложение
    backend = FakeBackend(broken=True)
    log = LogBackend(tmp_path / "speech.log")
    ann = Announcer(backend, fallback=log)

    # Act
    ann.announce("Ничего не слышно.")

    # Assert
    assert backend.heard == []
    assert ann.backend is log
    assert any("Ничего не слышно." in line for line in log.lines())


def test_close_releases_the_backend() -> None:
    # Arrange
    ann, backend, _ = announcer()

    # Act
    ann.close()

    # Assert
    assert backend.closed


def test_without_thread_announce_drains_inline() -> None:
    # Arrange: ``start()`` не вызван — очередь всё равно должна говорить
    ann, backend, _ = announcer(auto_drain=True)

    # Act
    ann.announce("Самотёком.")

    # Assert
    assert backend.heard == ["Самотёком."]


def test_thread_drains_without_caller_help() -> None:
    # Arrange: речь не должна ждать вывода приложения (§8)
    said = threading.Event()

    class Signalling(FakeBackend):
        def speak(self, text: str, *, interrupt: bool = False) -> None:
            super().speak(text, interrupt=interrupt)
            said.set()

    backend = Signalling()
    ann = Announcer(backend, clock=FakeClock(), auto_drain=False)
    ann.start(poll_s=0.01)
    try:
        # Act
        ann.announce("В фоне.")

        # Assert
        assert said.wait(2.0)
        assert backend.heard == ["В фоне."]
    finally:
        ann.stop()


# --- §3: события шины --------------------------------------------------------


def event(__kind: str, /, **payload: Any) -> Event:
    """Событие как его кладёт ядро (§3), без шины и провайдеров.

    Тип — позиционный: у ``approval_request`` в payload своё поле ``kind``.
    """
    return Event(ts="2026-12-03T00:00:00Z", session_id="s1", type=__kind, payload=payload)


@pytest.mark.parametrize(
    ("source", "kind", "payload", "phrase", "spoken"),
    [
        (
            "answer",
            "sentence",
            {"text": "Привет.", "index": 1},
            "Привет.",
            ["Привет."],
        ),
        (
            "answer",
            "done",
            {"sentences": 5, "elapsed_ms": 1200, "finish_reason": "stop"},
            "Ответ готов. Пять предложений.",
            ["Ответ готов. Пять предложений."],
        ),
        (
            "trace",
            "tool_call",
            {"step": 2, "name": "read_file", "args": {"path": "README.md"}, "call_id": "c"},
            "Шаг 2. Читаю файл README.md.",
            ["Шаг 2. Читаю файл README.md."],
        ),
        ("answer", "status", {"state": "cancelled"}, "Остановлено.", ["Остановлено."]),
        # §3 зовёт строку статус-бара «Подключаюсь.», §8.2 в речь — «Отправляю
        # запрос.»; для уха берём §8.2 (ADR-0010), подпись панели остаётся своей.
        ("answer", "status", {"state": "connecting"}, "Отправляю запрос.", ["Отправляю запрос."]),
        (
            "answer",
            "explain",
            {"text": "Я проверил файл."},
            "Поясняю. Я проверил файл.",
            ["Поясняю. Я проверил файл."],
        ),
        (
            "trace",
            "error",
            {"code": "network", "spoken": "Нет связи с сервером."},
            "Нет связи с сервером.",
            ["Нет связи с сервером."],
        ),
        (
            "answer",
            "approval_request",
            {"id": "a1", "kind": "write", "title": "Записать src/app.py", "detail": "3 строки"},
            "Требуется подтверждение. Записать src/app.py: 3 строки. Да, нет или объясни.",
            ["Требуется подтверждение. Записать src/app.py: 3 строки. Да, нет или объясни."],
        ),
        (
            "answer",
            "error",
            {"code": "internal", "message": "boom"},
            "Внутренняя ошибка приложения. Повторите позже.",
            ["Внутренняя ошибка приложения. Повторите позже."],
        ),
        # в речь не идут (§3): delta читает чанкер, остальное — панели и счётчики
        ("answer", "delta", {"text": "текст"}, None, []),
        ("answer", "reasoning", {"text": "думаю", "source": "provider"}, None, []),
        ("answer", "tool_result", {"call_id": "c", "ok": True, "summary": "готово"}, None, []),
        ("answer", "approval_result", {"id": "a1", "decision": "yes"}, None, []),
        ("answer", "usage", {"prompt": 10, "completion": 20, "total": 30}, None, []),
        ("answer", "status", {"state": "generating"}, None, []),
    ],
)
def test_event_maps_to_phrase_or_silence(
    source: SpeechSource,
    kind: str,
    payload: dict[str, Any],
    phrase: str | None,
    spoken: list[str],
) -> None:
    # Arrange: источник поставлен по панели события, чтобы правило 2 не мешало §3;
    # verbosity=detailed — иначе шаг инструмента молчит (§8.2, ADR-0010).
    ann, backend, clock = announcer(source=source, auto_drain=True, verbosity="detailed")
    clock.advance(LOW_IDLE_S)

    # Act
    got = EventSpeaker(ann).submit(event(kind, **payload))

    # Assert
    assert got == phrase
    assert backend.heard == spoken


def test_tool_without_step_drops_the_number() -> None:
    # Arrange: до Ф2 ядро не знает номера шага — «Шаг 0.» звучало бы поломкой
    ann, backend, clock = announcer(source="trace", auto_drain=True, verbosity="detailed")
    clock.advance(LOW_IDLE_S)

    # Act
    phrase = EventSpeaker(ann).submit(
        event("tool_call", step=0, name="get_weather", args={}, call_id="c")
    )

    # Assert: неизвестный инструмент называется, но не «под шагом»
    assert phrase == "Выполняю get_weather."
    assert backend.heard == ["Выполняю get weather."]


def test_tool_step_needs_detailed_to_be_heard() -> None:
    """§8.2 «low, только detailed»: на normal шаг не звучит, но событие не теряется."""
    # Arrange
    ann, backend, clock = announcer(source="trace", auto_drain=True)
    clock.advance(LOW_IDLE_S)

    # Act
    phrase = EventSpeaker(ann).submit(
        event("tool_call", step=2, name="read_file", args={"path": "README.md"}, call_id="c")
    )

    # Assert
    assert phrase is None
    assert backend.heard == []


def test_low_event_is_heard_only_after_idle() -> None:
    # Arrange
    ann, backend, _ = announcer(source="trace", auto_drain=True, verbosity="detailed")

    # Act: `tool_call` — низший приоритет, тишины не было
    EventSpeaker(ann).submit(
        event("tool_call", step=1, name="search", args={"query": "ключ"}, call_id="c")
    )

    # Assert
    assert backend.heard == []


def test_silent_events_need_no_backend() -> None:
    # Arrange
    ann, backend, _ = announcer(source="answer", auto_drain=True)

    # Act
    speaker = EventSpeaker(ann)

    # Assert: §3 — `sentence` озвучивается, `delta` читает чанкер молча
    assert speaker.submit(event("delta", text="часть")) is None
    assert speaker.submit(event("sentence", text="Целое.", index=2)) == "Целое."
    assert backend.heard == ["Целое."]


def test_approval_offers_three_choices() -> None:
    # Arrange: §7 — подтверждение обязано предлагать «объясни»
    ann, backend, _ = announcer(auto_drain=True)

    # Act
    EventSpeaker(ann).submit(
        event(
            "approval_request", id="a1", kind="shell", title="Списать баланс", detail="100 рублей"
        )
    )

    # Assert
    assert backend.heard == [
        "Требуется подтверждение. Списать баланс: 100 рублей. Да, нет или объясни."
    ]


def test_explain_is_heard_after_approval_choice() -> None:
    # Arrange: «объясни» из диалога должно прозвучать при любом источнике (П-1 шаг 6)
    ann, backend, _ = announcer(source="answer", auto_drain=True)

    # Act
    EventSpeaker(ann).submit(event("explain", text="Я сверил две строки."))

    # Assert
    assert backend.heard == ["Поясняю. Я сверил две строки."]


def test_core_event_satisfies_the_protocol() -> None:
    # Assert: слой речи не импортирует core, но принимает его события (§2)
    assert isinstance(event("done", sentences=1, elapsed_ms=1, finish_reason="stop"), EventLike)


def test_en_locale_maps_the_same_events() -> None:
    # Arrange: тот же набор событий на другой локали (§14 «набор повторяется на en»)
    ann, backend, clock = announcer(source="trace", auto_drain=True, verbosity="detailed")
    clock.advance(LOW_IDLE_S)
    speaker = EventSpeaker(ann, tr=translator("en"))

    # Act
    got = speaker.submit(
        event("tool_call", step=3, name="run_shell", args={"command": "ls"}, call_id="c")
    )

    # Assert
    assert got == "Step 3. Running command ls."
    assert backend.heard == ["Step 3. Running command ls."]


def test_consume_reads_a_bus_queue() -> None:
    # Arrange
    backend = FakeBackend()
    speaker = EventSpeaker(Announcer(backend, source="answer", clock=FakeClock()))

    async def _pump() -> None:
        queue: asyncio.Queue[Event] = asyncio.Queue()
        await queue.put(event("sentence", text="Готово.", index=1))
        task = asyncio.create_task(speaker.consume(queue))
        for _ in range(3):
            await asyncio.sleep(0)
        task.cancel()

    # Act
    run(_pump())

    # Assert: озвучка не держит поток — очередь шины читается дальше
    assert backend.heard == ["Готово."]


def test_auto_backends_end_with_log() -> None:
    # Arrange / Act
    backends = auto_backends()

    # Assert: журнал — всегда последний резерв, он доступен в любом окружении (§8)
    assert [backend.name for backend in backends] == ["nvda", "sapi", "speechd", "player", "log"]
    assert backends[-1].available()


def test_pick_backend_by_name(tmp_path: Path) -> None:
    # Arrange
    class NoVoice:
        name = "novoice"

        def available(self) -> bool:
            return False

        def speak(self, text: str, *, interrupt: bool = False) -> None:
            """Не вызывается: бэкенд недоступен."""

        def cancel(self) -> None:
            """Не вызывается."""

        def close(self) -> None:
            """Не вызывается."""

    candidates: list[Any] = [NoVoice(), LogBackend(tmp_path / "speech.log")]

    # Act / Assert
    assert pick_backend(override="log", candidates=candidates).name == "log"
    assert pick_backend(override="auto", candidates=candidates).name == "log"
    assert pick_backend(override="", candidates=candidates).name == "log"
    with pytest.raises(BackendUnavailable):
        pick_backend(override="novoice", candidates=candidates)
    with pytest.raises(BackendUnavailable):
        pick_backend(override="espeak", candidates=candidates)


@pytest.mark.parametrize("source", ["answer", "trace"])
def test_modal_events_are_heard_under_every_source(source: SpeechSource) -> None:
    # Arrange
    ann, backend, _ = announcer(source=source, auto_drain=True)

    # Act
    EventSpeaker(ann).submit(event("error", code="network", spoken="Нет связи."))

    # Assert: внепанельные реплики слышны всегда (§8 правило 2)
    assert backend.heard == ["Нет связи."]


def test_stop_leaves_every_queued_line_in_the_journal(tmp_path: Path) -> None:
    """Выход не съедает реплики: журнал — доказательство П-1 8–10 (§8, §13)."""

    # Arrange: очередь набрана, а поток не сделал ни одной итерации
    backend = LogBackend(tmp_path / "speech.log")
    ann = Announcer(backend, tr=translator("ru"), auto_drain=False)
    ann.announce("Первое предложение.")
    ann.announce("Второе предложение.")

    # Act
    ann.stop()
    ann.close()

    # Assert
    text = "\n".join(backend.lines())
    assert "Первое предложение." in text
    assert "Второе предложение." in text


def test_flush_writes_the_whole_queue_at_once(tmp_path: Path) -> None:
    """`flush` не выбирает по приоритету и не смотрит на паузы — пишет всё."""

    # Arrange
    backend = LogBackend(tmp_path / "speech.log")
    ann = Announcer(backend, tr=translator("ru"), auto_drain=False)
    ann.announce("Первая.")
    ann.announce("Вторая.")
    ann.announce("Третья.")

    # Act
    assert ann.flush() == 3

    # Assert: очередь пуста, журнал полный
    assert ann.pump() is None
    written = backend.lines()
    assert any("Первая." in line for line in written)
    assert any("Вторая." in line for line in written)
    assert any("Третья." in line for line in written)


def test_voice_backend_is_not_flushed_on_stop() -> None:
    """Голосу дописывать нечего: выход обрывает озвучку, а не тянет её (§8)."""

    # Arrange
    ann, backend, _ = announcer()
    ann.announce("Последнее.")

    # Act
    ann.stop()

    # Assert: реплика осталась в очереди и не была произнесена
    assert backend.heard == []
