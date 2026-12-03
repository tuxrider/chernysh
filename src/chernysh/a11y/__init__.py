"""Канал речи и карта клавиш — слой доступности (ТЗ §8, §9).

Слоя без ядра: он ничего не знает про провайдеров и умеет только превращать
готовый текст и готовые события в очерёдность реплик.

* :mod:`~chernysh.a11y.chunker` — поток ``delta`` → предложения (ТЗ §8.1);
* :mod:`~chernysh.a11y.speakable` — текст → произносимая строка (§8, п. 4–6);
* :mod:`~chernysh.a11y.announce` — очередь, приоритеты, barge-in, панель-источник
  и маппинг событий шины (§3, §8);
* :mod:`~chernysh.a11y.backends` — по файлу на канал: NVDA, SAPI5, speechd,
  плеер (Ф5) и журнал;
* ``keys.py`` — единая карта клавиш и slash-команд для CLI, Web и TUI (§9);
  ``docs/keys.md`` собирается из неё скриптом ``scripts/gen_keys.py``.

Зависимости слоя: ``types``, ``config``, ``i18n`` — и ничего из ``core``:
озвучка не должна тянуть сеть и провайдеров (ТЗ §2).
"""

from __future__ import annotations

from chernysh.a11y.announce import (
    Announcer,
    EventLike,
    EventSpeaker,
    auto_backends,
    pane_label,
    pick_backend,
)
from chernysh.a11y.backends.base import Backend, BackendUnavailable, Pane, Priority
from chernysh.a11y.chunker import Chunker, split_sentences
from chernysh.a11y.speakable import Speakable, speakable

__all__ = [
    "Announcer",
    "Backend",
    "BackendUnavailable",
    "Chunker",
    "EventLike",
    "EventSpeaker",
    "Pane",
    "Priority",
    "Speakable",
    "auto_backends",
    "pane_label",
    "pick_backend",
    "speakable",
    "split_sentences",
]
