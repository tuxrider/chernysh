"""SAPI5 — системный синтез Windows без экранного диктора (ТЗ §8, extra ``speech``).

Компонент поднимается лениво через ``comtypes.client.CreateObject``: тяжёлая
зависимость нужна только тем, кто реально говорит через систему (ADR-0007), а
без неё бэкенд просто недоступен. Флаги ``ISpeechVoice.Speak``: ``1`` —
асинхронно, ``2`` — вычистить очередь перед произнесением, значит обычный
вызов — ``1``, а ``urgent`` — ``3``.

Скорость чтения (``speech.rate``, −100…+100) ложится в ``Voice.Rate`` напрямую:
это то же поле, которое двигает ползунок в «Речь → Синтез речи», а подстройка
на месте есть в приёмке П-1 (шаг 10).
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

from .base import BackendUnavailable

if TYPE_CHECKING:
    from collections.abc import Callable

#: асинхронно:Speak возвращает управление сразу (иначе встанет поток UI)
ASYNC = 1

#: сбросить очередь: следующий текст звучит вместо текущего
PURGE_BEFORE_SPEAK = 2

PROG_ID = "SAPI.SpVoice"


def _create() -> Any:
    """Поднять COM-объект голоса; ``comtypes`` — опциональная зависимость."""
    import comtypes.client

    return comtypes.client.CreateObject(PROG_ID)


class SapiBackend:
    """Говорит через системный голос Windows, когда NVDA не запущен."""

    name = "sapi"
    journal = False

    def __init__(self, factory: Callable[[], Any] | None = None, *, rate: int = 0) -> None:
        self._factory = factory or _create
        self._rate = _clamp_rate(rate)
        self._voice: Any | None = None
        self._tried = False

    @property
    def rate(self) -> int:
        return self._rate

    def set_rate(self, rate: int) -> None:
        """Сменить скорость: применяется к следующему же ``speak``."""
        self._rate = _clamp_rate(rate)
        if self._voice is not None:
            self._voice.Rate = self._rate

    def available(self) -> bool:
        """Поднять компонент один раз; падение COM — «недоступен», не ошибка."""
        if not self._tried:
            self._tried = True
            self._voice = self._spawn()
        return self._voice is not None

    def speak(self, text: str, *, interrupt: bool = False) -> None:
        voice = self._require()
        flags = ASYNC | (PURGE_BEFORE_SPEAK if interrupt else 0)
        try:
            voice.Speak(text, flags)
        except Exception as err:
            self._voice = None
            self._tried = False
            raise BackendUnavailable(f"SAPI: Speak — {err}") from err

    def cancel(self) -> None:
        if self._voice is not None:
            with contextlib.suppress(Exception):  # заглушить не удалось — говорим дальше
                self._voice.Speak("", PURGE_BEFORE_SPEAK)

    def close(self) -> None:
        """Отпустить COM-объект: при следующем запуске поднимем заново."""
        self._voice = None
        self._tried = False

    def _spawn(self) -> Any | None:
        try:
            voice = self._factory()
        except Exception:  # noqa: BLE001 - нет comtypes, нет голоса, нет Windows
            return None
        with contextlib.suppress(Exception):  # голос без регулировки скорости тоже годится
            voice.Rate = self._rate
        return voice

    def _require(self) -> Any:
        if self._voice is None:
            raise BackendUnavailable("SAPI: голосовой компонент недоступен")
        return self._voice


def _clamp_rate(rate: int) -> int:
    """Привести к диапазону SAPI (−100…+100): конфиг мог прийти с чужой машинки."""
    return max(-100, min(100, int(rate)))


__all__ = ["ASYNC", "PROG_ID", "PURGE_BEFORE_SPEAK", "SapiBackend"]
