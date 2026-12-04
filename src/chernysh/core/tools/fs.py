"""Файловые инструменты (ТЗ §7): список, чтение, запись, правка с diff.

Все пути идут через :func:`~chernysh.core.tools.base.resolve_in_sandbox`:
выход за `sandbox_root` — это `ToolError("validation")`, а не исключение OS,
чтобы цикл мог сказать «файл вне песочницы» и продолжать диалог (§7, §17.1).

Лимиты (§7) — не защита от атаки, а защита внимания: 200 записей в списке,
20 КБ и 200 строк в чтении, 200 КБ в записи. Обрезанное помечается в
`summary`, потому что модель обязана знать, что видит не всё.
"""

from __future__ import annotations

import difflib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ...i18n import Translator
from .base import (
    KIB,
    ApprovalDraft,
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

#: лимиты таблицы §7
LIST_MAX_ENTRIES = 200
READ_MAX_BYTES = 20 * KIB
READ_MAX_LINES = 200
WRITE_MAX_BYTES = 200 * KIB
#: глубина обхода `list_dir`: дальше всё равно не влезет в 200 записей
LIST_MAX_DEPTH = 5
#: каталоги, которые не интересуют ни модель, ни пользователя
LIST_SKIP = frozenset(
    {".git", ".venv", "__pycache__", ".mypy_cache", ".ruff_cache", "node_modules"}
)
#: строк diff на «объясни» — дальше speech.log и панель и так показывают суть
DIFF_MAX_LINES = 40


@dataclass(slots=True, frozen=True)
class DiffStat:
    """Счётчик изменённых строк и сам diff (ТЗ §7 «подтверждение (diff)»)."""

    added: int
    removed: int
    lines: tuple[str, ...] = ()

    @property
    def unchanged(self) -> bool:
        return not self.added and not self.removed


def diff_stat(old: str, new: str, *, path: str = "") -> DiffStat:
    """Посчитать добавленные/удалённые строки и собрать unified diff.

    Тот же diff отдаётся на «объясни» (§7), поэтому считать его дважды нельзя —
    цифры и текст должны сходиться.
    """
    delta = tuple(
        difflib.unified_diff(
            old.splitlines(),
            new.splitlines(),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            lineterm="",
        )
    )
    added = sum(1 for line in delta if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in delta if line.startswith("-") and not line.startswith("---"))
    return DiffStat(added=added, removed=removed, lines=delta[:DIFF_MAX_LINES])


#: имена инструментов §7 — константы, потому что их цитируют CLI, тесты и ADR
LIST_DIR = "list_dir"
READ_FILE = "read_file"
WRITE_FILE = "write_file"
EDIT_FILE = "edit_file"


def fs_tools(tr: Translator) -> list[Tool]:
    """Четыре файловых инструмента с описаниями на языке пользователя (§17.5)."""
    return [
        Tool(
            spec=ToolSpec(
                name=LIST_DIR,
                description=tr.t("tool.fs.list_dir.desc"),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": tr.t("tool.fs.arg.path")},
                        "depth": {"type": "integer", "description": tr.t("tool.fs.arg.depth")},
                    },
                },
                max_bytes=8 * KIB,
                paths=("path",),
            ),
            handler=_list_dir,
        ),
        Tool(
            spec=ToolSpec(
                name=READ_FILE,
                description=tr.t("tool.fs.read_file.desc"),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": tr.t("tool.fs.arg.path")},
                        "start_line": {
                            "type": "integer",
                            "description": tr.t("tool.fs.arg.start_line"),
                        },
                        "max_lines": {
                            "type": "integer",
                            "description": tr.t("tool.fs.arg.max_lines"),
                        },
                    },
                    "required": ["path"],
                },
                max_bytes=READ_MAX_BYTES,
                max_lines=READ_MAX_LINES,
                paths=("path",),
            ),
            handler=_read_file,
        ),
        Tool(
            spec=ToolSpec(
                name=WRITE_FILE,
                description=tr.t("tool.fs.write_file.desc"),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": tr.t("tool.fs.arg.path")},
                        "content": {"type": "string", "description": tr.t("tool.fs.arg.content")},
                    },
                    "required": ["path", "content"],
                },
                confirm="always",
                max_bytes=4 * KIB,
                paths=("path",),
            ),
            handler=_write_file,
            preview=lambda args, ctx: _preview(args, ctx, kind="write", tr=tr),
        ),
        Tool(
            spec=ToolSpec(
                name=EDIT_FILE,
                description=tr.t("tool.fs.edit_file.desc"),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": tr.t("tool.fs.arg.path")},
                        "old_string": {"type": "string", "description": tr.t("tool.fs.arg.old")},
                        "new_string": {"type": "string", "description": tr.t("tool.fs.arg.new")},
                        "replace_all": {"type": "boolean"},
                    },
                    "required": ["path", "old_string", "new_string"],
                },
                confirm="always",
                max_bytes=4 * KIB,
                paths=("path",),
            ),
            handler=_edit_file,
            preview=lambda args, ctx: _preview(args, ctx, kind="edit", tr=tr),
        ),
    ]


# --- реализация --------------------------------------------------------------


def _list_dir(args: dict[str, object], ctx: ToolContext) -> ToolResult:
    root = resolve_in_sandbox(arg_str(args, "path", default="."), ctx.sandbox, must_exist=True)
    if not root.is_dir():
        raise ToolError(
            "validation",
            key="tool.err.not_dir",
            params={"path": display_path(root, ctx.sandbox)},
        )
    depth = arg_int(args, "depth", default=1, maximum=LIST_MAX_DEPTH)
    rows: list[str] = []
    extra = 0
    for entry in _walk(root, root, depth):
        if len(rows) >= LIST_MAX_ENTRIES:
            extra += 1
            continue
        rows.append(_describe(entry, root))
    clip = clip_output("\n".join(rows), max_bytes=8 * KIB)
    shown = len(clip.text.splitlines()) if clip.text else 0
    if extra:
        summary = ctx.tr.t("tool.list.summary_cut", n=LIST_MAX_ENTRIES)
    else:
        summary = ctx.tr.t("tool.list.summary", n=ctx.tr.count("unit.entry", shown, spell=False))
    return ToolResult(output=clip.text, summary=summary, clip=clip, detail=summary)


def _walk(root: Path, base: Path, depth: int) -> Sequence[Path]:
    """Обход на глубину `depth` с пропусканием служебных каталогов."""
    collected: list[Path] = []
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        folder, level = stack.pop()
        try:
            children = sorted(folder.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
        except OSError:
            children = []  # недоступный каталог (права, петля симлинков) считаем пустым
        for child in children:
            if child.name in LIST_SKIP:
                continue
            collected.append(child)
            if child.is_dir() and level + 1 < depth:
                stack.append((child, level + 1))
    return collected


def _describe(entry: Path, base: Path) -> str:
    """Строка списка: путь через «/», каталог — со слэшем, файл — с размером."""
    shown = display_path(entry, base)
    if entry.is_dir():
        return f"{shown}/"
    try:
        size = entry.stat().st_size
    except OSError:
        size = 0
    return f"{shown}  {size}"


def _read_file(args: dict[str, object], ctx: ToolContext) -> ToolResult:
    path = resolve_in_sandbox(arg_str(args, "path"), ctx.sandbox, must_exist=True)
    if path.is_dir():
        raise ToolError(
            "validation", key="tool.err.not_dir", params={"path": display_path(path, ctx.sandbox)}
        )
    head = path.read_bytes()[:4096]
    if looks_binary(head):
        raise ToolError(
            "binary", key="tool.err.binary", params={"path": display_path(path, ctx.sandbox)}
        )
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(1, arg_int(args, "start_line", default=1))
    if start > len(lines):
        raise ToolError(
            "validation",
            key="tool.err.past_end",
            params={
                "path": display_path(path, ctx.sandbox),
                "line": start,
                "total": ctx.tr.count("unit.line", len(lines), spell=False),
            },
        )
    wanted = arg_int(args, "max_lines", default=READ_MAX_LINES, maximum=READ_MAX_LINES)
    window = lines[start - 1 : start - 1 + wanted]
    clip = clip_output("\n".join(window), max_bytes=READ_MAX_BYTES)
    last = start + max(0, len(clip.text.splitlines())) - 1
    summary = ctx.tr.t(
        "tool.read.summary",
        path=display_path(path, ctx.sandbox),
        a=start,
        b=last,
        total=len(lines),
    )
    return ToolResult(output=clip.text, summary=summary, clip=clip, detail=summary)


def _write_file(args: dict[str, object], ctx: ToolContext) -> ToolResult:
    path = resolve_in_sandbox(arg_str(args, "path"), ctx.sandbox)
    content = arg_str(args, "content")
    _check_size(content, ctx)
    _store(path, content)
    shown = display_path(path, ctx.sandbox)
    summary = ctx.tr.t("tool.write.summary", path=shown, size=len(content))
    return ToolResult(output=summary, summary=summary, detail=summary)


def _edit_file(args: dict[str, object], ctx: ToolContext) -> ToolResult:
    path = resolve_in_sandbox(arg_str(args, "path"), ctx.sandbox, must_exist=True)
    old_string = arg_str(args, "old_string")
    new_string = arg_str(args, "new_string")
    if not old_string:
        raise ToolError("validation", key="tool.err.empty_old")
    text = _read_text_or_empty(path)
    hits = text.count(old_string)
    replace_all = bool(args.get("replace_all"))
    if not hits:
        raise ToolError(
            "validation", key="tool.err.no_match", params={"path": display_path(path, ctx.sandbox)}
        )
    if hits > 1 and not replace_all:
        raise ToolError(
            "validation",
            key="tool.err.ambiguous",
            params={"path": display_path(path, ctx.sandbox), "n": hits},
        )
    updated = (
        text.replace(old_string, new_string)
        if replace_all
        else text.replace(old_string, new_string, 1)
    )
    _check_size(updated, ctx)
    _store(path, updated)
    shown = display_path(path, ctx.sandbox)
    summary = ctx.tr.t("tool.edit.summary", path=shown, hits=1 if not replace_all else hits)
    return ToolResult(output=summary, summary=summary, detail=summary)


# --- внутреннее --------------------------------------------------------------


def _check_size(content: str, ctx: ToolContext) -> None:
    """200 КБ на запись (§7); больше — отказ, а не урезанный файл."""
    size = len(content.encode("utf-8", "replace"))
    if size > WRITE_MAX_BYTES:
        raise ToolError(
            "too_large",
            key="tool.err.too_large",
            params={"size": size, "limit": WRITE_MAX_BYTES},
        )


def _read_text_or_empty(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def _store(path: Path, content: str) -> None:
    """Записать файл внутри sandbox; родительские каталоги создаются там же."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def _preview(
    args: dict[str, object], ctx: ToolContext, *, kind: str, tr: Translator
) -> ApprovalDraft:
    """Черновик подтверждения до записи на диск (§7, §8.2).

    Для `write_file` сравниваем с существующим содержимым: «файл новый» и
    «файл изменён» — разные предупреждения, и пользователю важно услышать и
    путь, и цену.
    """
    path = resolve_in_sandbox(arg_str(args, "path"), ctx.sandbox)
    shown = display_path(path, ctx.sandbox)
    if kind == "write":
        new = arg_str(args, "content")
        _check_size(new, ctx)
        stat = diff_stat(_read_text_or_empty(path), new, path=shown)
    else:
        text = _read_text_or_empty(path)
        old_string = arg_str(args, "old_string")
        if not text:
            raise ToolError("not_found", key="tool.err.not_found", params={"path": shown})
        if old_string not in text:
            raise ToolError("validation", key="tool.err.no_match", params={"path": shown})
        stat = diff_stat(text, text.replace(old_string, arg_str(args, "new_string")), path=shown)
    return ApprovalDraft(
        kind=kind,  # type: ignore[arg-type]
        title=tr.t("tool.title.file", path=shown),
        detail=diff_detail(tr, stat),
        lines=stat.lines,
    )


def diff_detail(tr: Translator, stat: DiffStat) -> str:
    """«добавлено 3 строки, удалено 1» — ровно golden-строка §7 и §8.2.

    Числа цифрами, форма падежа — из `unit.line` (§7 показывает «3 строки»,
    примечание §8.2 — словами; расхождение зафиксировано в ADR-0015).
    """
    if stat.removed and stat.added:
        return tr.t(
            "tool.diff.both",
            add=tr.count("unit.line", stat.added, spell=False),
            removed=stat.removed,
        )
    if stat.added:
        return tr.t("tool.diff.added", count=tr.count("unit.line", stat.added, spell=False))
    if stat.removed:
        return tr.t("tool.diff.removed", count=stat.removed)
    return tr.t("tool.diff.same")


__all__ = [
    "DIFF_MAX_LINES",
    "EDIT_FILE",
    "LIST_DIR",
    "LIST_MAX_ENTRIES",
    "READ_FILE",
    "READ_MAX_BYTES",
    "READ_MAX_LINES",
    "WRITE_FILE",
    "WRITE_MAX_BYTES",
    "DiffStat",
    "diff_detail",
    "diff_stat",
    "fs_tools",
]
