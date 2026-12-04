"""Диспетчер речи: очередь, приоритеты, barge-in и панель-источник (ТЗ §8).

Ядро и фронтенды говорят в один метод — :meth:`Announcer.announce`. Он
нормализует текст через :func:`chernysh.a11y.speakable.speakable`, решает,
положена реплике очередь (правило 2 — панель-источник из ``F7``, «выкл» глушит
всё), и ставит её по приоритету (правило 1). Бэкенд выбирается один раз при
старте (:func:`pick_backend`, порядок — таблица §8) и про очередь не знает.

Потока по умолчанию нет: ``speak`` у всех бэкендов неблокирующий, поэтому
:meth:`announce` кладёт реплику и сразу отдаёт её бэкенду. :meth:`start` нужен
Web-серверу, где события приходят из цикла asyncio, а говорить надо вне потока
запроса.

Маппинг событий шины во фразы — :class:`EventSpeaker` (ТЗ §3). Два уточнения к
таблице §3, оба про модальное подтверждение:

* ``explain`` озвучивается при любом источнике, а не только когда открыта
  панель «Ход работы»: это ответ на выбор «объясни» в диалоге, и молчание
  ломает шаг 6 приёмки П-1;
* ``status`` озвучивается только в состояниях ``connecting``/``cancelled`` —
  ``generating``/``idle`` меняются на каждый запрос и превратили бы речь в
  трещотку (§4.2 «не заикаться»).
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, cast, runtime_checkable

from chernysh.a11y.backends.base import (
    PANE_KEYS,
    SOURCE_CYCLE,
    Backend,
    BackendUnavailable,
    Pane,
    Priority,
    SpeechSource,
)
from chernysh.a11y.backends.log import LogBackend
from chernysh.a11y.backends.nvda import NvdaBackend
from chernysh.a11y.backends.nvda import running as nvda_running
from chernysh.a11y.backends.player import PlayerBackend
from chernysh.a11y.backends.sapi import SapiBackend
from chernysh.a11y.backends.speechd import SpeechdBackend
from chernysh.a11y.speakable import Speakable, Verbosity, speakable
from chernysh.i18n import Translator, translator

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

#: `low` звучит, только если очередь пуста столько секунд (§8 правило 1)
LOW_IDLE_S = 0.7

#: максимум реплик в очереди: дальше вытесняется самое позднее неважное
QUEUE_LIMIT = 64

#: состояния статуса, которые положено произносить (§3, без трещотки)
SPOKEN_STATUSES = frozenset({"connecting", "cancelled"})


@dataclass(frozen=True, slots=True)
class _Item:
    """Один элемент очереди речи."""

    text: str
    priority: Priority


@runtime_checkable
class EventLike(Protocol):
    """Минимум события для озвучки: тип и поля (:class:`chernysh.core.events.Event`).

    Слой речи не импортирует ``core`` (ТЗ §2), поэтому берёт структуру, а не
    класс: модели pydantic подходят сюда сами, а тесты собирают событие строкой
    без тяги к шине и провайдерам.
    """

    @property
    def type(self) -> str:
        """Тип события из таблицы §3."""
        ...

    @property
    def payload(self) -> Mapping[str, object]:
        """Поля события."""
        ...


def screen_reader() -> str:
    """Имя обнаруженного диктора экрана, иначе ``""`` (§5 требует строки в `doctor`).

    Пробуются только каналы самого скринридера: журнал и плеер — это речь
    Chernysh, а не диктор, и «скринридер обнаружен» про них врать не должно.
    Диктор может стоять и молчать в фоне — `testIfRunning` и коннект к speechd
    это ловят, поэтому проба активная, но безопасная: ни одного звука.

    NVDA ищется и без клиентской библиотеки (`nvda_running`): диктор читает
    терминал сам, и именно ради этого §11 просит нас молчать. Разница между
    «диктор есть» и «канал `speakText` есть» — в строке `doctor` (ADR-0018).
    """
    for backend in (NvdaBackend(), SpeechdBackend()):
        with contextlib.suppress(Exception):
            if backend.available():
                name = backend.name
                backend.close()
                return name
            backend.close()
    if nvda_running():
        return "nvda"
    return ""


def auto_backends(*, log_path: Path | None = None, rate: int = 0) -> tuple[Backend, ...]:
    """Порядок проб по таблице §8: NVDA → SAPI (Windows), speechd → плеер (Linux), журнал."""
    return (
        NvdaBackend(),
        SapiBackend(rate=rate),
        SpeechdBackend(),
        PlayerBackend(),
        LogBackend(log_path),
    )


def pick_backend(
    *,
    override: str = "",
    candidates: Sequence[Backend] | None = None,
    log_path: Path | None = None,
    rate: int = 0,
) -> Backend:
    """Бэкенд по имени (``speech.backend``) или первый доступный по порядку §8.

    Args:
        override: значение ``speech.backend``; пусто или ``auto`` — автовыбор.
        candidates: список проб; по умолчанию :func:`auto_backends`.
        log_path: куда журналу писать реплики (приёмка П-1 сверяет ``speech.log``
            с golden-строками §8.2).
        rate: скорость чтения для SAPI (``speech.rate``).

    Raises:
        BackendUnavailable: указанный бэкенд не отвечает или его нет в списке.
    """
    if candidates is None:
        candidates = auto_backends(log_path=log_path, rate=rate)
    wanted = override.strip().lower()
    if wanted and wanted not in {"auto", "авто"}:
        for backend in candidates:
            if backend.name == wanted:
                if backend.available():
                    return backend
                raise BackendUnavailable(f"бэкенд {wanted!r} недоступен")
        raise BackendUnavailable(f"неизвестный бэкенд {wanted!r}")
    for backend in candidates:
        if backend.available():
            return backend
    raise BackendUnavailable("нет доступного бэкенда речи")  # pragma: no cover - журнал жив всегда


class Announcer:
    """Очередь речи поверх одного бэкенда (ТЗ §8 правила 1–3)."""

    def __init__(
        self,
        backend: Backend,
        *,
        tr: Translator | None = None,
        verbosity: Verbosity = "normal",
        enabled: bool = True,
        source: SpeechSource = "answer",
        clock: Callable[[], float] = time.monotonic,
        low_idle_s: float = LOW_IDLE_S,
        queue_limit: int = QUEUE_LIMIT,
        fallback: Backend | None = None,
        auto_drain: bool = True,
    ) -> None:
        """Собрать очередь поверх ``backend``.

        Args:
            backend: чем говорить (обычно :func:`pick_backend`).
            tr: локаль нормализации текста; по умолчанию :data:`i18n.DEFAULT_LOCALE`.
            verbosity: подробности про латиницу и пути (``F8``, ТЗ §8, п. 5).
            enabled: ``speech.source`` != off.
            source: источник озвучки (``F7``): ответ, ход работы или выкл.
            clock: часы для правила 700 мс — в тестах подменяются.
            low_idle_s: сколько очередь должна простоять пустой ради `low`.
            queue_limit: длинна очереди; дальше вытесняется старое.
            fallback: куда падать, если бэкенд отмолчится (по умолчанию — журнал).
            auto_drain: произносить сразу; ``False`` — копить и ждать :meth:`drain`.
        """
        self._backend = backend
        self._tr = tr if tr is not None else translator()
        self._verbosity = verbosity
        self._enabled = enabled
        self._source: SpeechSource = source
        self._clock = clock
        self._low_idle_s = low_idle_s
        self._queue_limit = max(1, queue_limit)
        self._auto_drain = auto_drain
        self._fallback = fallback
        self._queue: deque[_Item] = deque()
        self._last: Speakable | None = None
        self._speaking = ""
        self._idle_since = clock()
        self._dropped = 0
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # --- состояние ---------------------------------------------------------

    @property
    def backend(self) -> Backend:
        return self._backend

    @property
    def translator(self) -> Translator:
        return self._tr

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def source(self) -> SpeechSource:
        """Текущий источник озвучки — шаг обхода ``F7`` (ТЗ §9)."""
        return self._source

    @property
    def pending(self) -> int:
        """Сколько реплик ждут очереди."""
        return len(self._queue)

    @property
    def speaking(self) -> str:
        """Текст, отданный бэкенду последним (нужен для «повтори», ``F2``)."""
        return self._speaking

    @property
    def dropped(self) -> int:
        """Сколько реплик отброшено правилами — диагноз для тестов и логов."""
        return self._dropped

    @property
    def verbosity(self) -> Verbosity:
        """Текущая подробность речи — по ней решают, озвучивать ли шаги (§8.2)."""
        return self._verbosity

    def set_enabled(self, enabled: bool) -> None:
        """Выключить речь совсем (``Ctrl`` переключатель, ``speech.source = off``)."""
        self._enabled = enabled
        if not enabled:
            self.cancel()

    def set_source(self, source: SpeechSource) -> None:
        """Задать источник озвучки; «выкл» глушит очередь (§9, `/speak off`)."""
        self._source = source
        if source == "off":
            self.cancel()

    def set_verbosity(self, verbosity: Verbosity) -> None:
        """Изменить подробности речи (``F8``, ТЗ §8, п. 5) без пересборки очереди."""
        self._verbosity = verbosity

    def cycle_source(self) -> SpeechSource:
        """``F7``: ответ → ход работы → выкл → ответ (порядок §9)."""
        index = SOURCE_CYCLE.index(self._source)
        self._source = SOURCE_CYCLE[(index + 1) % len(SOURCE_CYCLE)]
        if self._source == "off":
            self.cancel()
        return self._source

    # --- речь --------------------------------------------------------------

    def announce(
        self,
        text: str,
        *,
        priority: Priority = "normal",
        pane: Pane | None = None,
    ) -> bool:
        """Поставить реплику в очередь; ``False`` — если правила её не пустили.

        Args:
            text: что сказать (можно с разметкой — нормализует :func:`speakable`).
            priority: ``urgent`` прерывает, ``normal`` встает в очередь,
                ``low`` доживает только до пустого хода (§8 правило 1).
            pane: панель-владелица реплики; ``None`` — вне панелей (ошибки,
                подтверждения, итог), такое звучит при любом источнике, кроме
                «выкл».

        Returns:
            Ушла ли реплика в очередь.
        """
        if not self._enabled:
            return False
        if self._source == "off":
            self._dropped += 1
            return False
        if pane is not None and pane != self._source:
            self._dropped += 1
            return False
        spoken = speakable(text, tr=self._tr, verbosity=self._verbosity)
        if spoken.is_empty:
            return False
        self._last = spoken
        if priority == "low" and (self._queue or not self._idle_for(self._low_idle_s)):
            self._dropped += 1
            return False
        self._enqueue(spoken.text, priority)
        if self._auto_drain and self._thread is None:
            self.drain()
        return True

    def pump(self) -> str | None:
        """Отдать бэкенду одну реплику; ``None`` — если говорить нечего."""
        with self._lock:
            if not self._queue:
                self._idle_since = self._clock()
                return None
            item = self._queue.popleft()
            if item.priority == "low" and not self._idle_for(self._low_idle_s):
                self._dropped += 1
                return None
            self._speak(item.text, item.priority)
            return item.text

    def drain(self) -> int:
        """Прокачать очередь до пустого хода; вернуть число произнесённых реплик."""
        spoken = 0
        while self.pump() is not None:
            spoken += 1
        return spoken

    def cancel(self) -> int:
        """``Esc``: молчать — очередь в мусор, текущая реплика сброшена (§8 правило 3)."""
        with self._lock:
            dropped = len(self._queue)
            self._queue.clear()
            self._dropped += dropped
            self._idle_since = self._clock()
        self._backend.cancel()
        return dropped

    def repeat(self) -> bool:
        """``F2``/«повтори»: ещё раз произнести последнюю реплику."""
        if not self._enabled or not self._speaking:
            return False
        self._speak(self._speaking, "normal")
        return True

    def repeat_block(self) -> bool:
        """``F9`` «сказать полностью»: прочесть последнюю пропущенную вставку целиком."""
        if not self._enabled or self._last is None:
            return False
        for block in reversed(self._last.blocks):
            self._speak(block.text, "normal")
            return True
        return False

    # --- поток -------------------------------------------------------------

    def start(self, *, poll_s: float = 0.05) -> None:
        """Гонять очередь в фоне: речь не должна ждать HTTP-запроса или вывода."""
        if self._thread is not None or not self._enabled:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, args=(poll_s,), daemon=True)
        self._thread.start()

    def flush(self) -> int:
        """Долить всё, что уже стоит в очереди, не глядя на паузы.

        Нужно журналу: ``speech.log`` — доказательство П-1 8–10, и реплика не
        должна пропасть только потому, что приложение вышло раньше, чем фон
        успел её забрать. Голосу такое не нужно — его обрывает выход.
        """
        with self._lock:
            items = list(self._queue)
            self._queue.clear()
        for item in items:
            self._speak(item.text, item.priority)
        return len(items)

    def stop(self) -> None:
        """Остановить фон (завершение приложения).

        Журнал сначала доливаем, иначе последние реплики хода теряются: поток
        мог не успеть ни одной итерации, а ``Esc``-обрезка здесь ни при чём.
        """
        thread = self._thread
        self._thread = None
        if thread is not None:
            self._stop.set()
            thread.join(timeout=2.0)
        if getattr(self._backend, "journal", False):
            self.flush()

    def close(self) -> None:
        """Закрыть бэкенд (и журнал, и COM, и соединение speechd — что установлено)."""
        self._backend.close()

    def _loop(self, poll_s: float) -> None:
        while not self._stop.wait(poll_s):
            self.drain()

    def _enqueue(self, text: str, priority: Priority) -> None:
        """Поставить реплику: `urgent` — в голову, переполнение — выбросить старое.

        Между собой `urgent` идут в порядке очереди: приветствие и подсказка —
        две важные реплики подряд, и переставлять их местами права нет (§8,
        §11). В голову вставка лишь для того, чтобы опередить `normal`/`low`.
        """
        item = _Item(text, priority)
        with self._lock:
            if priority == "urgent":
                offset = 0
                while offset < len(self._queue) and self._queue[offset].priority == "urgent":
                    offset += 1
                self._queue.insert(offset, item)
                return
            if len(self._queue) >= self._queue_limit:
                self._evict()
            self._queue.append(item)

    def _evict(self) -> None:
        """Очередь полна: жертвуем самой старой неважной репликой — свежая важнее."""
        for index, item in enumerate(self._queue):
            if item.priority != "urgent":
                del self._queue[index]
                self._dropped += 1
                return

    def _speak(self, text: str, priority: Priority) -> None:
        """Отдать реплику бэкенду; отказ — падение на журнал, речь не должна ронять app."""
        if priority == "urgent":
            self._backend.cancel()
        try:
            self._backend.speak(text, interrupt=priority == "urgent")
        except BackendUnavailable:
            self._backend = self._dead_backend_fallback()
            self._backend.speak(text, interrupt=priority == "urgent")
        self._speaking = text

    def _dead_backend_fallback(self) -> Backend:
        if self._fallback is None:
            self._fallback = LogBackend()
        return self._fallback

    def _idle_for(self, seconds: float) -> bool:
        return (self._clock() - self._idle_since) >= seconds


class EventSpeaker:
    """Событие шины → реплика (ТЗ §3): приоритет и панель берутся из таблицы.

    Фразы берутся из каталога i18n: ядро кладёт в ``payload`` числа и коды, а
    как это произносится по-русски и по-английски — решает локаль (§17.5).
    """

    def __init__(self, announcer: Announcer, *, tr: Translator | None = None) -> None:
        self._ann = announcer
        self._tr = tr if tr is not None else announcer.translator

    def submit(self, event: EventLike) -> str | None:
        """Озвучить событие; вернуть фразу, если она отправлена в очередь."""
        phrase = self._phrase(event)
        if phrase is None:
            return None
        text, priority, pane = phrase
        self._ann.announce(text, priority=priority, pane=pane)
        return text

    def __call__(self, event: EventLike) -> str | None:
        return self.submit(event)

    async def consume(self, queue: asyncio.Queue[EventLike]) -> None:
        """Озвучивать подписку шины, пока задачу не отменят (нужен Web-серверу, Ф3).

        Реплики идут в поток :class:`Announcer`, поэтому цикл не встаёт на время
        произнесения: ``await`` освобождает поток до следующего события.
        """
        while True:
            self.submit(await queue.get())

    def _phrase(self, event: EventLike) -> tuple[str, Priority, Pane | None] | None:
        payload = event.payload
        match event.type:
            case "sentence":
                return str(payload.get("text", "")), "normal", "answer"
            case "done":
                return self._done(payload), "normal", None
            case "error":
                return self._error(payload), "urgent", None
            case "approval_request":
                return self._approval(payload), "urgent", None
            case "explain":
                text = str(payload.get("text", ""))
                phrase = _p(self._tr, "speech.explain", {"text": text}, fallback=text)
                return phrase, "normal", None
            case "notice":
                # ADR-0013: деградация профиля — одна реплика за сессию; вне панели,
                # чтобы слышать её при любом `speech.source` (как ошибку и объяснение).
                return str(payload.get("text", "")), "normal", None
            case "tool_call":
                # §8.2: шаг инструмента произносится только на «подробно».
                if self._ann.verbosity != "detailed":
                    return None
                return self._tool(payload), "low", "trace"
            case "approval_result":
                # §3 относит событие к «Ходу работы», но §8.2 требует golden-фразу
                # отказа: незрячий обязан услышать, что действие не выполнено.
                # Согласование двух таблиц зафиксировано в ADR-0010.
                if str(payload.get("decision", "")) == "no":
                    return self._tr.t("speech.denied"), "normal", None
                return None
            case "status":
                return self._status(str(payload.get("state", "")))
        # delta, reasoning, tool_result, usage — в речь не идут (§3)
        return None

    def _done(self, payload: Mapping[str, object]) -> str:
        # Число и падеж согласует локаль: «два предложения», «пять предложений»
        # (§8.2), поэтому фраза собирается из `unit.sentence`, а не из цифры.
        count = self._tr.count("unit.sentence", _num(payload.get("sentences")), capitalize=True)
        return self._tr.t("speech.done", count=count)

    def _approval(self, payload: Mapping[str, object]) -> str:
        return self._tr.t(
            "speech.approval",
            title=str(payload.get("title", "")),
            detail=str(payload.get("detail", "")),
        )

    def _error(self, payload: Mapping[str, object]) -> str:
        """Готовую фразу ошибки формирует ядро (§3) — фронтенд её не сочиняет."""
        spoken = payload.get("spoken")
        if isinstance(spoken, str) and spoken:
            return spoken
        code = str(payload.get("code", "internal"))
        retry = payload.get("retry_in")
        return self._tr.t(
            f"error.{code}.spoken",
            n=_num(retry),
            total=3,
        )

    def _tool(self, payload: Mapping[str, object]) -> str:
        """Действие из ``tool_call``: «Шаг 2. Читаю файл README.md.» (§8.2).

        Без номера шага (``step`` = 0 — так кладет ядро до Ф2) фраза короче:
        «Читаю файл README.md.» — «Шаг 0.» звучало бы как ошибка.
        """
        name = str(payload.get("name", ""))
        params = _params(payload.get("args"))
        action = _p(self._tr, f"tool.{name}", params) or _p(
            self._tr, "tool.other", {"name": name}, fallback=name
        )
        step = _num(payload.get("step"))
        if step <= 0:
            return action
        return self._tr.t("speech.tool_step", step=step, action=action)

    def _status(self, state: str) -> tuple[str, Priority, Pane | None] | None:
        """Статус озвучивается только в двух состояниях — см. docstring модуля."""
        if state not in SPOKEN_STATUSES:
            return None
        if state == "cancelled":
            return self._tr.t("speech.cancelled"), "normal", None
        # §8.2 произносит «Отправляю запрос.», а не «Подключаюсь.»: статус-бар
        # (Ф3) остаётся на status.*, речь — на golden-строке.
        return self._tr.t("speech.request_sending"), "low", None


def pane_label(pane: Pane, tr: Translator | None = None) -> str:
    """Название панели для сводки (``F7``/``F8``) — из каталога локалей."""
    return (tr if tr is not None else translator()).t(PANE_KEYS[pane])


def pane_summary(
    pane: str,
    tr: Translator,
    *,
    steps: int = 0,
    errors: int = 0,
    sentences: int = 0,
    entries: int = 0,
) -> str:
    """Сводка панели для `#announcer` и `F6` (§10.3 п. 6, golden §8.2).

    «Панель Ход работы. Двенадцать шагов, две ошибки.» — числа словами до 20
    (§8 п. 4), род и падеж берёт каталог (`unit.step`, `unit.error`); пустая
    панель называется пустой, а не «нулём».
    """
    bits: list[str] = []
    for unit, value in (
        ("step", steps),
        ("error", errors),
        ("sentence", sentences),
        ("entry", entries),
    ):
        if value:
            bits.append(tr.count(f"unit.{unit}", value))
    label = pane_label(cast("Pane", pane), tr)
    if not bits:
        return tr.t("speech.panel_empty", pane=label)
    return tr.t("speech.panel_summary", pane=label, summary=", ".join(bits))


def _p(
    tr: Translator,
    key: str,
    params: Mapping[str, object] | None = None,
    *,
    fallback: str = "",
) -> str:
    """Фраза по ключу; неизвестный ключ не производит мусор вроде ``tool.foo``.

    Подстановки идут словарём, а не ``**kwargs``: аргумент инструмента может
    называться ``fallback`` и перехватить служебный параметр.
    """
    phrase = tr.phrase(key, **(dict(params) if params else {}))
    if "{" in phrase:  # не хватило аргумента — озвучивать скобки бессмысленно
        return fallback
    return phrase or fallback


def _num(raw: object) -> int:
    """Число из payload: ядро кладёт int, конфиг и JSON могут дать строку."""
    if isinstance(raw, bool):
        return int(raw)
    if isinstance(raw, int):
        return raw
    try:
        return int(str(raw))
    except ValueError:
        return 0


def _params(raw: object) -> dict[str, object]:
    """Аргументы инструмента как подстановки в фразу: строки и числа, не схемы."""
    params: dict[str, object] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            if isinstance(key, str) and isinstance(value, str | int):
                params[key] = value
    return params


__all__ = [
    "LOW_IDLE_S",
    "QUEUE_LIMIT",
    "SPOKEN_STATUSES",
    "Announcer",
    "EventLike",
    "EventSpeaker",
    "auto_backends",
    "pane_label",
    "pane_summary",
    "pick_backend",
]
