"""Бэкенд «журнал» — резервный канал речи и мера приёмки (ТЗ §8, §13 П-1).

Пишет произнесённые реплики в ``speech.log`` в каталоге данных: по нему
сверяют golden-строки §8.2 там, где системного TTS нет (CI, WSL, чужая машина).
Всегда доступен и стоит в конце списка проб, поэтому очередь и приоритеты
проверяются на нём так же, как на NVDA.

Формат строки — ``дата-время-Z пробел флаг пробел текст``, где ``!`` значит
«реплика прервала звучащую», ``-`` — «речь сброшена» (:meth:`Announcer.cancel`).
Флаг нужен приёмке П-1: без него не отличить barge-in от обычной фразы.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from chernysh.config import speech_log_path

if TYPE_CHECKING:
    from pathlib import Path

#: код флага: реплика прервала звучащую (`Announcer.announce` с ``urgent``)
INTERRUPTED = "!"

#: код флага: речь сброшена (`Announcer.cancel`)
CANCELLED = "-"


class LogBackend:
    """Произносит в файл: то же самое, что услышал бы пользователь."""

    name = "log"
    journal = True  # запись — доказательство П-1, её не выбрасываем

    def __init__(self, path: Path | None = None) -> None:
        self._path = path if path is not None else speech_log_path()

    @property
    def path(self) -> Path:
        return self._path

    def available(self) -> bool:
        return True

    def speak(self, text: str, *, interrupt: bool = False) -> None:
        self._write(INTERRUPTED if interrupt else " ", text)

    def cancel(self) -> None:
        self._write(CANCELLED, "")

    def close(self) -> None:
        """Ручки не держим — файл открывается на запись каждой реплики."""

    def lines(self) -> list[str]:
        """Содержимое журнала для сверки с golden-строками (пусто, если файла нет)."""
        if not self._path.exists():
            return []
        return self._path.read_text(encoding="utf-8").splitlines()

    def _write(self, flag: str, text: str) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {flag} {text}\n" if text else f"{stamp} {flag}\n")


__all__ = ["CANCELLED", "INTERRUPTED", "LogBackend"]
