"""Контракт бэкенда речи (ТЗ §8).

Бэкенд произносит уже готовую строку: очерёдность, приоритеты и фильтр
панелей держит :mod:`chernysh.a11y.announce`, а бэкенд знает только «как
говорить в этой системе». Благодаря этому очередь тестируется на подставном
бэкенде, а вызовы NVDA/SAPI/speechd живут по файлу на платформу.

Метод :meth:`Backend.speak` обязан быть неблокирующим: он отдаёт реплику
системе и сразу возвращается (``SPEVF_ASYNC`` у SAPI, своя очередь у NVDA и
speechd). Иначе ``urgent`` не смог бы прервать говорящее (§8 правило 1), а
поток приложения встал бы на время фразы.
"""

from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

#: срочность реплики (ТЗ §8 правило 1)
Priority = Literal["urgent", "normal", "low"]

#: панель-источник озвучки (ТЗ §9, клавиша ``F7``)
Pane = Literal["dialog", "trace", "answer"]

#: обход ``F7``: диалог → ход работы → ответ → диалог
PANE_CYCLE: tuple[Pane, ...] = ("dialog", "trace", "answer")

#: метки панелей для сводки по ``F7`` — ключи каталога i18n
PANE_KEYS: dict[Pane, str] = {
    "dialog": "pane.dialog",
    "trace": "pane.trace",
    "answer": "pane.answer",
}


class BackendUnavailable(RuntimeError):
    """Бэкенд не отвечает — диспетчер пробует следующий по списку (§8)."""


@runtime_checkable
class Backend(Protocol):
    """Один способ произнести текст: NVDA, SAPI5, speechd или журнал."""

    name: str

    def available(self) -> bool:
        """Можно ли говорить этим бэкендом прямо сейчас."""
        ...

    def speak(self, text: str, *, interrupt: bool = False) -> None:
        """Произнести; ``interrupt`` — сначала заглушить то, что звучит (§8 правило 1)."""
        ...

    def cancel(self) -> None:
        """Молчать: сбросить текущую реплику (``Esc``)."""
        ...

    def close(self) -> None:
        """Освободить ресурсы: закрыть соединение speechd, выгрузить COM."""
        ...


__all__ = ["PANE_CYCLE", "PANE_KEYS", "Backend", "BackendUnavailable", "Pane", "Priority"]
