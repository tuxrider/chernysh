"""`search` (ТЗ §7): подстрока в файлах песочницы, 50 совпадений, 20 строк контекста.

Отдельно проверяется то, за чем инструмент и делают: бинарники и гигантские
файлы не попадают в вывод модели, путь показан относительно песочницы и через
«/» (§8, п. 5), а срезанный список честно назван срезанным.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from chernysh.core.tools import Tool, ToolContext, ToolError, search_tools
from chernysh.core.tools.search import (
    SEARCH,
    SEARCH_MAX_CONTEXT,
    SEARCH_MAX_FILE_BYTES,
    SEARCH_MAX_RESULTS,
)
from chernysh.i18n import Translator


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    return project


@pytest.fixture
def ctx(sandbox: Path, tr: Translator) -> ToolContext:
    return ToolContext(sandbox=sandbox, tr=tr)


@pytest.fixture
def tools(tr: Translator) -> Callable[[str], Tool]:
    return lambda name: next(tool for tool in search_tools(tr) if tool.name == name)


def write(root: Path, rel: str, body: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


def test_search_finds_case_insensitively_and_shows_relative_paths(ctx, tools) -> None:
    # Arrange
    write(ctx.sandbox, "src/app.py", "def Handle():\n    return 1\n")

    # Act
    result = tools(SEARCH).run({"query": "handle"}, ctx)

    # Assert: путь относительно корня и через «/» (§8), строка целиком
    assert result.output == "src/app.py:1: def Handle():"
    assert result.summary == "Найдено 1 совпадение"


def test_search_refuses_an_empty_query(ctx, tools) -> None:
    # Act / Assert: пустой запрос — отказ, а не обход всех файлов
    with pytest.raises(ToolError) as seen:
        tools(SEARCH).run({"query": "   "}, ctx)
    assert seen.value.speak(ctx.tr) == "Совпадений не найдено"


def test_search_glob_limits_the_files(ctx, tools) -> None:
    # Arrange
    write(ctx.sandbox, "a.py", "ищи")
    write(ctx.sandbox, "b.txt", "ищи")

    # Act
    result = tools(SEARCH).run({"query": "ищи", "glob": "*.py"}, ctx)

    # Assert
    assert result.output.splitlines() == ["a.py:1: ищи"]


def test_search_walks_nested_paths_and_skips_service_dirs(ctx, tools) -> None:
    # Arrange
    write(ctx.sandbox, "pkg/mod/deep.py", "нужно")
    write(ctx.sandbox, ".venv/lib/site.py", "нужно")
    write(ctx.sandbox, ".git/hook.py", "нужно")

    # Act
    result = tools(SEARCH).run({"query": "нужно"}, ctx)

    # Assert
    assert result.output.splitlines() == ["pkg/mod/deep.py:1: нужно"]


def test_search_caps_results_and_says_so(ctx, tools) -> None:
    # Arrange: больше совпадений, чем лимит §7
    write(ctx.sandbox, "many.txt", "\n".join("находка" for _ in range(SEARCH_MAX_RESULTS + 7)))

    # Act
    result = tools(SEARCH).run({"query": "находка"}, ctx)

    # Assert: модель обязана знать, что видела не всё
    assert len(result.output.splitlines()) == SEARCH_MAX_RESULTS
    assert result.summary == f"Показаны первые {SEARCH_MAX_RESULTS} совпадений, остальное обрезано"


def test_search_context_is_bounded_by_twenty_lines(ctx, tools) -> None:
    # Arrange
    body = "\n".join(f"строка {i}" for i in range(1, 61))
    write(ctx.sandbox, "big.txt", body)

    # Act: запрос контекста больше лимита — потолок из §7
    result = tools(SEARCH).run({"query": "строка 30", "context": 999}, ctx)

    # Assert: совпадение + не больше 20 соседних строк, помеченных отступом
    rows = result.output.splitlines()
    assert rows[0] == "big.txt:30: строка 30"
    assert len(rows) == SEARCH_MAX_CONTEXT + 1
    assert rows[1] == "    20| строка 20"
    assert rows[-1] == "    40| строка 40"


def test_search_skips_binary_and_oversized_files(ctx, tools) -> None:
    # Arrange
    (ctx.sandbox / "blob.bin").write_bytes(b"\x00needle\x00" + bytes(range(256)))
    write(
        ctx.sandbox,
        "huge.txt",
        "needle\n" + "x" * SEARCH_MAX_FILE_BYTES,
    )

    # Act
    result = tools(SEARCH).run({"query": "needle"}, ctx)

    # Assert: ни бинарник, ни файл сверх лимита в вывод не попали (§7)
    assert result.output == ""
    assert result.summary == "Найдено 0 совпадений"


def test_search_outside_the_sandbox_is_refused(ctx, tools) -> None:
    # Act / Assert
    with pytest.raises(ToolError) as seen:
        tools(SEARCH).run({"query": "x", "path": ".."}, ctx)
    assert seen.value.code == "validation"


def test_search_spec_declares_its_arguments_in_i18n(tools) -> None:
    # Act
    spec = tools(SEARCH).spec

    # Assert: описание и подсказки аргументов — переводимые строки (§17.5)
    assert spec.name == SEARCH
    assert spec.confirm == "never"
    assert set(spec.parameters["properties"]) == {"query", "path", "glob", "max_results", "context"}
    assert spec.description and not spec.description.startswith("tool.")
