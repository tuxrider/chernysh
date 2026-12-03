"""speech-dispatcher — синтез Linux (ТЗ §8).

ctypes вместо питоновской обёртки ``python-speechd``: та тянет GLib и GTK, а
нужны четыре функции — ``spd_open``, ``spd_say``, ``spd_cancel``, ``spd_close``.
Библиотека ищется по двум именам (``.so.2`` и без версии), потому что в разных
дистрибутивах SONAME разный.

Приоритеты speechd: ``SPD_MESSAGE`` (4) — обычный поток речи, ``SPD_IMPORTANT``
(3) — реплика, которой можно прервать звучащую: приоритет задаёт сам
демон, а не мы.
"""

from __future__ import annotations

import ctypes
from typing import Any

from .base import BackendUnavailable

#: имена библиотеки в порядке проб (SONAME зависит от дистрибутива)
LIB_NAMES = ("libspeechd.so.2", "libspeechd.so")

#: ``spd_priority_t`` из speechd_protocol.h
PRIORITY_DEFAULT = 0
PRIORITY_IMPORTANT = 3
PRIORITY_MESSAGE = 4

CLIENT_NAME = "chernysh"


def _load(names: tuple[str, ...] = LIB_NAMES) -> Any:
    """Первая загрузившаяся библиотека speechd; ``None`` — если их нет."""
    for name in names:
        try:
            return ctypes.CDLL(name)
        except OSError:  # noqa: S112 - следующее имя из LIB_NAMES, не ошибка
            continue
    return None


class SpeechdBackend:
    """Говорит через демон speech-dispatcher (Orca и другие клиенты — такие же)."""

    name = "speechd"
    journal = False

    def __init__(
        self,
        library: Any | None = None,
        *,
        client: str = CLIENT_NAME,
        channel: str = "default",
    ) -> None:
        self._lib: Any | None = library
        self._owned = library is None
        self._client = client
        self._channel = channel
        self._opened = False

    def available(self) -> bool:
        """Поднять соединение с демоном; молчаливый отказ — «недоступен»."""
        if self._opened:
            return True
        if self._lib is None:
            self._lib = _load()
        if self._lib is None:
            return False
        try:
            self._configure(self._lib)
            error = ctypes.c_int()
            conn = self._lib.spd_open(
                self._client, self._channel, ctypes.byref(error), PRIORITY_MESSAGE
            )
        except (OSError, AttributeError, TypeError):
            self._lib = None
            return False
        self._opened = bool(conn) and error.value == 0
        return self._opened

    def speak(self, text: str, *, interrupt: bool = False) -> None:
        lib = self._require()
        priority = PRIORITY_IMPORTANT if interrupt else PRIORITY_MESSAGE
        if interrupt:
            self.cancel()
        if int(lib.spd_say(priority, text.encode("utf-8"))) != 0:
            raise BackendUnavailable(f"speechd: spd_say отклонил реплику ({priority})")

    def cancel(self) -> None:
        if self._lib is not None and self._opened:
            self._lib.spd_cancel()

    def close(self) -> None:
        """Закрыть соединение, только если сами его открывали."""
        if self._lib is not None and self._opened and self._owned:
            self._lib.spd_close()
        self._opened = False

    @staticmethod
    def _configure(lib: Any) -> None:
        """Согласовать сигнатуры: без restype ``spd_open`` вернёт мусор."""
        lib.spd_open.restype = ctypes.c_char_p
        lib.spd_open.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_int,
        ]
        lib.spd_say.restype = ctypes.c_int
        lib.spd_say.argtypes = [ctypes.c_int, ctypes.c_char_p]
        lib.spd_cancel.restype = ctypes.c_int
        lib.spd_close.restype = ctypes.c_int

    def _require(self) -> Any:
        if not self._opened or self._lib is None:
            raise BackendUnavailable("speechd: соединение с демоном не поднято")
        return self._lib


__all__ = [
    "CLIENT_NAME",
    "LIB_NAMES",
    "PRIORITY_DEFAULT",
    "PRIORITY_IMPORTANT",
    "PRIORITY_MESSAGE",
    "SpeechdBackend",
]
