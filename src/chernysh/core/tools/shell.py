"""`run_shell` (ТЗ §7): без `shell=True`, в sandbox, с таймаутом и чисткой окружения.

Три вещи здесь важнее удобства:

* **никакого шелла** — команда делится на аргументы сама (§7), иначе `x && rm -rf`
  становится способом выполнить то, что пользователь не подтверждал;
* **окружение без токенов** — `clean_env` выкидывает `GIGACHAT_*`, `OPENAI_*`
  и company-ключи (§7), потому что дочерний процесс читает их как угодно;
* **kill по таймауту** с озвучкой «команда прервана по таймауту» (§7) —
  зависшая команда не имеет права вешать цикл чата.

Интерактивные программы запрещены (§7): `stdin=DEVNULL` их убивает сразу, а
список ниже даёт понятный отказ вместо молчаливого «ничего не вышло».
"""

from __future__ import annotations

import os
import shlex
import subprocess
import time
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
    clean_env,
    clip_output,
)

#: лимит вывода §7 — 100 строк
SHELL_MAX_LINES = 100
#: потолок байт в выводе (чтобы 100 строк по 10 КБ не стали 1 МБ в истории)
SHELL_MAX_BYTES = 64 * KIB
#: таймаут по умолчанию и его граница (§7: `timeout_s=30`)
SHELL_TIMEOUT_S = 30
SHELL_MAX_TIMEOUT_S = 300
#: флаги, превращающие пакетный запуск в REPL (§7: интерактив запрещён и с ними)
INTERACTIVE_FLAGS: dict[str, frozenset[str]] = {
    "python": frozenset({"-i"}),
    "python3": frozenset({"-i"}),
    "node": frozenset({"-i", "--repl"}),
    "ruby": frozenset({"-i"}),
    "perl": frozenset({"-d"}),
}

#: программы, которым нужен tty: без него они молча завершаются или висят
INTERACTIVE = frozenset(
    {
        "vim",
        "vi",
        "nvim",
        "nano",
        "emacs",
        "pico",
        "less",
        "more",
        "most",
        "htop",
        "top",
        "node",
        "irb",
        "sqlplus",
        "mysql",
        "psql",
        "python",
        "python3",
        "py",
    }
)
#: что ещё запрещаем: шелл-обёртки, через которые трюк с `&&` возвращается
SHELL_WRAPPERS = frozenset({"sh", "bash", "zsh", "fish", "cmd", "cmd.exe", "powershell", "pwsh"})


#: имя инструмента §7; подтверждается всегда (§16: пункт приёмки Ф2)
RUN_SHELL = "run_shell"


def shell_tools(tr: Translator, *, default_timeout: int = SHELL_TIMEOUT_S) -> list[Tool]:
    """Один инструмент `run_shell`; подтверждение — всегда (§7, §16 DoD Ф2)."""
    return [
        Tool(
            spec=ToolSpec(
                name=RUN_SHELL,
                description=tr.t("tool.shell.desc"),
                parameters={
                    "type": "object",
                    "properties": {
                        "command": {
                            "type": "string",
                            "description": tr.t("tool.shell.arg.command"),
                        },
                        "timeout_s": {
                            "type": "integer",
                            "description": tr.t("tool.shell.arg.timeout"),
                        },
                    },
                    "required": ["command"],
                },
                confirm="always",
                timeout_s=default_timeout,
                max_bytes=SHELL_MAX_BYTES,
                max_lines=SHELL_MAX_LINES,
            ),
            handler=_run_shell,
            preview=lambda args, ctx: _preview(args, ctx, tr),
        )
    ]


def _preview(args: dict[str, object], ctx: ToolContext, tr: Translator) -> ApprovalDraft:
    """Заготовка подтверждения: команда целиком и что она сделает (§7).

    `detail` — про длину и таймаут: «выполнить команду из 3 аргументов,
    30 с». Подробностей про «что делает команда» у нас нет (это объясняет
    модель на «объясни»), поэтому врать в golden-строке мы не можем.
    """
    command = arg_str(args, "command")
    argv = split_command(command)
    return ApprovalDraft(
        kind="shell",
        title=tr.t("tool.title.shell", command=command.strip()[:120]),
        detail=tr.t("tool.shell.detail", n=len(argv), timeout=_timeout(args, ctx)),
        lines=(command,),
    )


def split_command(command: str) -> list[str]:
    """Разобрать строку команды в argv без `shell=True` (§7).

    Windows и POSIX кавычатся по-разному: `posix=False` сохранял бы кавычки в
    токенах, и `subprocess` получил бы `"git"`. Поэтому на Windows кавычки
    снимаем вручную, а на POSIX доверяем `shlex`.
    """
    text = command.strip()
    if not text:
        raise ToolError("validation", key="tool.shell.empty")
    if os.name == "nt":
        tokens = [token.strip('"').strip("'") for token in shlex.split(text, posix=False)]
    else:
        tokens = shlex.split(text)
    return [token for token in tokens if token]


def _run_shell(args: dict[str, object], ctx: ToolContext) -> ToolResult:
    command = arg_str(args, "command")
    argv = split_command(command)
    _refuse_interactive(argv, ctx)
    timeout = _timeout(args, ctx)
    started = time.monotonic()
    process = subprocess.Popen(
        argv,
        cwd=str(ctx.sandbox),
        env=clean_env(ctx.env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, stderr = process.communicate()
        raise ToolError(
            "timeout",
            key="tool.shell.timeout",
            params={"seconds": timeout, "command": command.strip()[:80]},
            message=stdout or "",
        ) from None
    return _report(args, ctx, argv, stdout, stderr, process.returncode, started)


def _report(
    args: dict[str, object],
    ctx: ToolContext,
    argv: list[str],
    stdout: str,
    stderr: str,
    code: int | None,
    started: float,
) -> ToolResult:
    """Собрать вывод для модели и сводку для «Хода работы» (§3, §7)."""
    body = stdout.rstrip("\n")
    if stderr.strip():
        body = f"{body}\n\nstderr:\n{stderr.rstrip()}" if body else f"stderr:\n{stderr.rstrip()}"
    clip = clip_output(body, max_bytes=SHELL_MAX_BYTES, max_lines=SHELL_MAX_LINES)
    status = ctx.tr.t("tool.shell.ok") if not code else ctx.tr.t("tool.shell.code", code=code)
    summary = f"{argv[0]}: {status}"
    if clip.dropped_lines:
        summary = ctx.tr.t("tool.shell.cut", n=clip.dropped_lines)
    return ToolResult(
        ok=not code,
        output=clip.text,
        summary=summary,
        elapsed_ms=max(1, int((time.monotonic() - started) * 1000)),
        clip=clip,
        detail=summary,
        code="" if not code else "internal",
    )


def _refuse_interactive(argv: list[str], ctx: ToolContext) -> None:
    """Запрет интерактивных программ и шелл-обёрток (§7)."""
    head = Path(argv[0]).name.lower()
    if head in SHELL_WRAPPERS:
        raise ToolError(
            "validation", key="tool.shell.wrapper", params={"name": argv[0]}, message=argv[0]
        )
    program = head.removesuffix(".exe")
    if program in INTERACTIVE and len(argv) == 1:
        raise ToolError("validation", key="tool.shell.interactive", params={"name": argv[0]})
    # первый аргумент, а не любой: `-i` у pip или apt — это другой флаг
    flags = INTERACTIVE_FLAGS.get(program)
    if flags and len(argv) > 1 and argv[1] in flags:
        raise ToolError("validation", key="tool.shell.interactive", params={"name": argv[0]})


def _timeout(args: dict[str, object], ctx: ToolContext) -> int:
    """Сколько ждать: аргумент модели, потолок 300 с, дефолт из конфига (§5)."""
    return arg_int(args, "timeout_s", default=ctx.timeout_s, maximum=SHELL_MAX_TIMEOUT_S)


__all__ = [
    "INTERACTIVE",
    "INTERACTIVE_FLAGS",
    "RUN_SHELL",
    "SHELL_MAX_LINES",
    "SHELL_TIMEOUT_S",
    "SHELL_WRAPPERS",
    "shell_tools",
    "split_command",
]
