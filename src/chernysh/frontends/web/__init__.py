"""Веб-фронтенд (ТЗ §10): сервер, SSE и статика одной страницы.

Пакет знает ядро только как потребитель: события §3, `Agent` §6.1,
`ToolRuntime` §7, `Sessions` §6.3. Логику агента здесь не дублируют (§17.8), а
строки не заводят свои (§17.5) — всё приходит с сервера.
"""

from __future__ import annotations

from .server import (
    PANES,
    STATIC_DIR,
    MissingWebExtra,
    WebApp,
    create_app,
    keys_document,
    page_html,
    serve,
    sse_frame,
)

__all__ = [
    "PANES",
    "STATIC_DIR",
    "MissingWebExtra",
    "WebApp",
    "create_app",
    "keys_document",
    "page_html",
    "serve",
    "sse_frame",
]
