"""Бэкенды речи — по одному файлу на канал (ТЗ §8).

Каждый модуль умеет ровно одно: произнести готовую строку этим способом.
Очерёдность, приоритеты и фильтры панелей знает
:mod:`chernysh.a11y.announce`, тут их нет. Исключение — :mod:`log`: он пишет
журнал и всегда доступен, поэтому служит и резервом, и мерой приёмки.

Все бэкенды поднимаются лениво: импорт пакета не должен требовать NVDA,
``comtypes`` или ``libspeechd`` — иначе пакет разваливается в CI и на чужой
машине (ТЗ §17.8: окружение поднимается ``uv sync`` без системных зависимостей).
"""

from __future__ import annotations

from .base import (
    PANE_KEYS,
    SOURCE_CYCLE,
    Backend,
    BackendUnavailable,
    Pane,
    Priority,
    SpeechSource,
)
from .log import LogBackend
from .nvda import NvdaBackend
from .player import PlayerBackend
from .sapi import SapiBackend
from .speechd import SpeechdBackend

__all__ = [
    "PANE_KEYS",
    "SOURCE_CYCLE",
    "Backend",
    "BackendUnavailable",
    "LogBackend",
    "NvdaBackend",
    "Pane",
    "PlayerBackend",
    "Priority",
    "SapiBackend",
    "SpeechSource",
    "SpeechdBackend",
]
