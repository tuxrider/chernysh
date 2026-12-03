"""Офлайн-плеер TTS — заглушка канала (ТЗ §8, строка ``Linux: плеер``).

Настоящий офлайн-синтез (Piper, RHVoice) относится к фазе Ф5: в v1 его нет, и
бэкенд всегда отвечает «недоступен». Файл нужен затем, чтобы список проб §8
совпадал со спецификацией и читался как он, а не как набор случайных строк:
когда Ф5 добавит синтез, менять придётся только этот модуль.
"""

from __future__ import annotations

from .base import BackendUnavailable


class PlayerBackend:
    """Плеер офлайн-синтеза: в v1 недоступен ни при каких условиях."""

    name = "player"
    journal = False

    def available(self) -> bool:
        return False

    def speak(self, text: str, *, interrupt: bool = False) -> None:
        raise BackendUnavailable("player: офлайн-синтез появится в фазе Ф5")

    def cancel(self) -> None:
        """Нечего отменять — бэкенд никогда не говорил."""

    def close(self) -> None:
        """Ресурсов нет."""


__all__ = ["PlayerBackend"]
