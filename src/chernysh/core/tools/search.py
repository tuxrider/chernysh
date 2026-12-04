"""Поиск по sandbox (ТЗ §7 `search`): 50 совпадений, 20 строк контекста.

Регулярки намеренно нет: `query` — подстрока. Модель, которая хочет regex,
получит `re.error` на произвольном вводе, а пользователю этот отказ ничем не
объяснишь; подстрока плюс `glob` закрывают 90 % запросов (§7).
"""

from __future__ import annotations

import fnmatch
from pathlib import Path

from ...i18n import Translator
from .base import (
    KIB,
    Tool,
    ToolContext,
    ToolError,
    ToolResult,
    ToolSpec,
    arg_int,
    arg_str,
    clip_output,
    display_path,
    looks_binary,
    resolve_in_sandbox,
)

#: лимиты §7
SEARCH_MAX_RESULTS = 50
SEARCH_MAX_CONTEXT = 20
#: файлы больше не читаем: 1 МБ текста — это уже не «найти строку»
SEARCH_MAX_FILE_BYTES = 1024 * KIB
#: каталоги-исключения те же, что у `list_dir`
SEARCH_SKIP = frozenset(
    {".git", ".venv", "__pycache__", ".mypy_cache", ".ruff_cache", "node_modules"}
)


#: имя инструмента §7 — константа, его цитируют CLI (`/tools`) и тесты
SEARCH = "search"


def search_tools(tr: Translator) -> list[Tool]:
    """Один инструмент `search` с описанием на языке пользователя (§17.5)."""
    return [
        Tool(
            spec=ToolSpec(
                name=SEARCH,
                description=tr.t("tool.search.desc"),
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": tr.t("tool.search.arg.query")},
                        "glob": {"type": "string", "description": tr.t("tool.search.arg.glob")},
                        "path": {"type": "string", "description": tr.t("tool.fs.arg.path")},
                        "max_results": {
                            "type": "integer",
                            "description": tr.t("tool.search.arg.max_results"),
                        },
                        "context": {
                            "type": "integer",
                            "description": tr.t("tool.search.arg.context"),
                        },
                    },
                    "required": ["query"],
                },
                max_bytes=16 * KIB,
                paths=("path",),
            ),
            handler=_search,
        )
    ]


def _search(args: dict[str, object], ctx: ToolContext) -> ToolResult:
    query = arg_str(args, "query")
    if not query.strip():
        raise ToolError("validation", key="tool.search.empty")
    root = resolve_in_sandbox(arg_str(args, "path", default="."), ctx.sandbox, must_exist=True)
    pattern = arg_str(args, "glob", default="*")
    limit = arg_int(args, "max_results", default=SEARCH_MAX_RESULTS, maximum=SEARCH_MAX_RESULTS)
    context = arg_int(args, "context", default=0, maximum=SEARCH_MAX_CONTEXT)
    needle = query.lower()
    rows: list[str] = []
    hits = 0
    for file in _files(root, pattern):
        hits = _collect(file, root, needle, context, rows, hits, limit)
        if hits >= limit:
            break
    clip = clip_output("\n".join(rows), max_bytes=16 * KIB)
    if hits >= limit:
        summary = ctx.tr.t("tool.search.summary_cut", n=limit)
    else:
        summary = ctx.tr.t("tool.search.summary", n=ctx.tr.count("unit.hit", hits, spell=False))
    return ToolResult(output=clip.text, summary=summary, clip=clip, detail=summary, code="")


def _files(root: Path, pattern: str) -> list[Path]:
    """Файлы под `pattern` (glob по относительному пути), бинарники отсекаются позже."""
    if root.is_file():
        return [root]
    found: list[Path] = []
    for path in sorted(root.rglob("*"), key=lambda p: str(p).lower()):
        if not path.is_file():
            continue
        if any(part in SEARCH_SKIP for part in path.parts):
            continue
        if fnmatch.fnmatch(display_path(path, root), pattern):
            found.append(path)
    return found


def _collect(
    file: Path,
    root: Path,
    needle: str,
    context: int,
    rows: list[str],
    hits: int,
    limit: int,
) -> int:
    """Собрать совпадения одного файла; вернуть общее число найденных."""
    try:
        if file.stat().st_size > SEARCH_MAX_FILE_BYTES:
            return hits
        head = file.read_bytes()[:4096]
    except OSError:
        return hits
    if looks_binary(head):
        return hits
    lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
    shown = display_path(file, root)
    for number, line in enumerate(lines, start=1):
        if needle not in line.lower():
            continue
        if hits >= limit:
            return hits
        hits += 1
        rows.append(f"{shown}:{number}: {line.strip()[:200]}")
        rows.extend(_around(lines, number, context))
    return hits


def _around(lines: list[str], number: int, context: int) -> list[str]:
    """Соседние строки вокруг совпадения — не больше `context` всего (§7).

    Сама совпавшая строка уже напечатана отдельной строкой вывода, поэтому её
    здесь нет; окно делится поровну до и после, чтобы «контекст» не превратился
    в сорок строк на одно совпадение.
    """
    if not context:
        return []
    before = context // 2
    lo = max(0, number - 1 - before)
    high = min(len(lines), number + (context - before))
    return [
        f"    {index + 1}| {lines[index].strip()[:200]}"
        for index in range(lo, high)
        if index + 1 != number
    ]


__all__ = [
    "SEARCH",
    "SEARCH_MAX_CONTEXT",
    "SEARCH_MAX_FILE_BYTES",
    "SEARCH_MAX_RESULTS",
    "search_tools",
]
