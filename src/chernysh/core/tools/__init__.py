"""Инструменты агента (ТЗ §7): спецификация, sandbox, подтверждение, выполнение.

Ядро знает только :class:`ToolSpec` и :class:`ToolRuntime`; какие именно
инструменты есть и как они устроены — в `fs.py`, `search.py`, `shell.py`,
`webfetch.py`. Протоколы провайдеров про инструменты не договариваются:
конвертация `ToolSpec` в `tools[]`/`functions[]` живёт в адаптерах (§7, §17.4).
"""

from __future__ import annotations

from ...i18n import Translator
from .base import (
    APPROVAL_TIMEOUT_S,
    KIB,
    ApprovalRequest,
    Approver,
    ConfirmPolicy,
    Decision,
    Tool,
    ToolContext,
    ToolError,
    ToolResult,
    ToolSpec,
    clean_env,
    resolve_in_sandbox,
)
from .fs import EDIT_FILE, LIST_DIR, READ_FILE, WRITE_FILE, fs_tools
from .runtime import Outcome, ToolRuntime
from .search import SEARCH, search_tools
from .shell import RUN_SHELL, shell_tools
from .webfetch import WEB_FETCH, web_tools


def default_tools(tr: Translator) -> list[Tool]:
    """Семь инструментов §7 в том порядке, в котором их видит модель.

    Args:
        tr: переводчик — описания и ошибки говорят на языке пользователя (§17.5).

    Returns:
        Список для :class:`~chernysh.core.tools.runtime.ToolRuntime`.
        `web_fetch` идёт последним: он единственный выходит в сеть мимо
        провайдера и требует своей SSRF-границы (§7, §19 п. 25, ADR-0016).
    """
    return [*fs_tools(tr), *search_tools(tr), *shell_tools(tr), *web_tools(tr)]


__all__ = [
    "APPROVAL_TIMEOUT_S",
    "EDIT_FILE",
    "KIB",
    "LIST_DIR",
    "READ_FILE",
    "RUN_SHELL",
    "SEARCH",
    "WEB_FETCH",
    "WRITE_FILE",
    "ApprovalRequest",
    "Approver",
    "ConfirmPolicy",
    "Decision",
    "Outcome",
    "Tool",
    "ToolContext",
    "ToolError",
    "ToolResult",
    "ToolRuntime",
    "ToolSpec",
    "clean_env",
    "default_tools",
    "fs_tools",
    "resolve_in_sandbox",
    "search_tools",
    "shell_tools",
    "web_tools",
]
