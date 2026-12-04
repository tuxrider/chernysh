"""`run_shell` (ТЗ §7): без оболочки, в песочнице, с чисткой окружения и таймаутом.

Команды берутся те, что есть и на Windows, и на POSIX: `sys.executable -c` —
это тот же Python, на котором идут тесты. Проверки именно про безопасность:
оболочки запрещены, токены ребёнку не передаются, зависшая команда убивается.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from chernysh.core.tools import Tool, ToolContext, ToolError, shell_tools
from chernysh.core.tools.base import clean_env
from chernysh.core.tools.shell import (
    RUN_SHELL,
    SHELL_MAX_BYTES,
    SHELL_MAX_LINES,
    SHELL_MAX_TIMEOUT_S,
    SHELL_TIMEOUT_S,
    _timeout,
    split_command,
)
from chernysh.i18n import Translator

PY = Path(sys.executable).as_posix()


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    return project


@pytest.fixture
def ctx(sandbox: Path, tr: Translator) -> ToolContext:
    return ToolContext(sandbox=sandbox, tr=tr, timeout_s=SHELL_TIMEOUT_S)


@pytest.fixture
def tools(tr: Translator) -> Callable[[str], Tool]:
    return lambda name: next(tool for tool in shell_tools(tr) if tool.name == name)


def py(code: str, *, timeout: int = 10) -> dict[str, object]:
    return {"command": f'{PY} -c "{code}"', "timeout_s": timeout}


def test_split_command_removes_quotes_on_both_platforms() -> None:
    # Act / Assert: токен `"git"` в argv означал бы shell=True на другой культуре кавычек
    assert split_command('git commit -m "первый коммит"') == [
        "git",
        "commit",
        "-m",
        "первый коммит",
    ]
    assert split_command("ls   -la") == ["ls", "-la"]


def test_split_command_refuses_an_empty_line() -> None:
    # Act / Assert
    with pytest.raises(ToolError) as seen:
        split_command("   ")
    assert seen.value.code == "validation"


@pytest.mark.skipif(os.name != "nt", reason="windows-разделители путей")
def test_split_command_keeps_windows_paths_whole() -> None:
    # Act / Assert: обратный слэш не должен съесться posix-разбором
    assert split_command(r'C:\tools\rg.exe -n "a b"') == [r"C:\tools\rg.exe", "-n", "a b"]


@pytest.mark.parametrize("wrapper", ["sh -c 'rm -rf /'", "cmd /c dir", "powershell -Command ls"])
def test_shells_and_wrappers_are_refused(wrapper: str, ctx, tools) -> None:
    # Act / Assert: §7 требует argv без шелла — обёртка обходит весь sandbox (§7, ADR-0014)
    with pytest.raises(ToolError) as seen:
        tools(RUN_SHELL).run({"command": wrapper}, ctx)
    assert seen.value.code == "validation"
    assert "запрещены" in seen.value.speak(ctx.tr)


@pytest.mark.parametrize("program", ["vim", "python -i"])
def test_interactive_programs_are_refused(program: str, ctx, tools) -> None:
    # Act / Assert: без tty они висят или молча выходят (§7)
    with pytest.raises(ToolError) as seen:
        tools(RUN_SHELL).run({"command": program}, ctx)
    assert seen.value.code == "validation"
    assert "Интерактивная команда запрещена" in seen.value.speak(ctx.tr)


def test_command_runs_inside_the_sandbox_and_its_output_is_returned(ctx, tools) -> None:
    # Act
    result = tools(RUN_SHELL).run(py("import os; print(os.getcwd())"), ctx)

    # Assert: cwd — корень песочницы (§7)
    assert result.ok
    assert Path(result.output.strip()) == ctx.sandbox
    assert result.summary.endswith(": Команда завершилась без ошибок")


def test_stderr_reaches_the_model_and_nonzero_code_is_a_failure(ctx, tools) -> None:
    # Act
    result = tools(RUN_SHELL).run(
        py("import sys; print('oops', file=sys.stderr); sys.exit(3)"), ctx
    )

    # Assert
    assert not result.ok
    assert result.code == "internal"
    assert "oops" in result.output and "stderr:" in result.output
    assert result.summary.endswith("Код возврата 3")


def test_output_is_cut_at_one_hundred_lines_with_the_spec_phrase(ctx, tools) -> None:
    # Act
    result = tools(RUN_SHELL).run(py("print(chr(10).join(str(i) for i in range(300)))"), ctx)

    # Assert: ровно формулировка §7 — «вывод обрезан, N строк»
    assert len(result.output.splitlines()) == SHELL_MAX_LINES
    assert result.summary == f"вывод обрезан, {300 - SHELL_MAX_LINES} строк"


def test_output_never_exceeds_the_byte_cap(ctx, tools) -> None:
    # Act
    result = tools(RUN_SHELL).run(py("print('x' * 500000)"), ctx)

    # Assert
    assert len(result.output.encode("utf-8")) <= SHELL_MAX_BYTES


def test_hanging_command_is_killed_and_said_so(ctx, tools) -> None:
    # Act / Assert
    with pytest.raises(ToolError) as seen:
        tools(RUN_SHELL).run(py("import time; time.sleep(30)", timeout=1), ctx)
    spoken = seen.value.speak(ctx.tr)
    assert seen.value.code == "timeout"
    assert spoken.startswith("Команда прервана по таймауту 1 с")


def test_child_environment_has_no_provider_tokens(monkeypatch, ctx, tools) -> None:
    # Arrange: токены лежат в окружении родителя
    monkeypatch.setenv("GIGACHAT_CLIENT_SECRET", "secret")
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("PATH", os.environ["PATH"])

    # Act
    result = tools(RUN_SHELL).run(
        py("import os; print(int('GIGACHAT_CLIENT_SECRET' in os.environ))"), ctx
    )

    # Assert
    assert result.output.strip() == "0"


def test_clean_env_keeps_only_what_a_process_needs(monkeypatch) -> None:
    # Arrange
    monkeypatch.setenv("GIGACHAT_CLIENT_SECRET", "s")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "s")
    monkeypatch.setenv("MY_OWN_VAR", "keepme")

    # Act
    env = clean_env(
        {"PATH": "/usr/bin", "GIGACHAT_TOKEN": "t", "AWS_KEY": "t", "TZ": "Europe/Moscow"}
    )

    # Assert: белый список (§7) — ни одного секрета, и ничего лишнего
    assert env == {"PATH": "/usr/bin"}
    assert not any(name.startswith("GIGACHAT_") for name in env)


def test_elapsed_ms_and_preview_shape(ctx, tools) -> None:
    # Act
    result = tools(RUN_SHELL).run(py("print(1)"), ctx)
    draft = tools(RUN_SHELL).preview({"command": "python -c print(1)"}, ctx)  # type: ignore[misc]

    # Assert: длительность есть (§3 `tool_result.elapsed_ms`)
    assert result.elapsed_ms >= 0
    assert draft.kind == "shell"
    assert draft.title == "Выполнить python -c print(1)"
    assert draft.detail.startswith("Без оболочки")


def test_timeout_argument_is_capped_and_defaults_from_config(ctx, tools) -> None:
    # Act / Assert: потолок 300 с, по умолчанию — из конфига (§5)

    assert _timeout({"timeout_s": 10_000}, ctx) == SHELL_MAX_TIMEOUT_S
    assert _timeout({}, ctx) == SHELL_TIMEOUT_S
