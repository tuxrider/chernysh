"""Файловые инструменты (ТЗ §7): песочница, лимиты, diff и отказы.

Здесь проверяются три обещания фазы: инструменты не выходят за `sandbox_root`,
не затыкают модель гигантским выводом и показывают человеку ровно тот diff,
который потом попадёт в историю (§6.3) и в речь (§8.2).
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from pathlib import Path

import pytest

from chernysh.core.tools import Tool, ToolContext, ToolError, fs_tools
from chernysh.core.tools.base import display_path, resolve_in_sandbox
from chernysh.core.tools.fs import (
    DIFF_MAX_LINES,
    EDIT_FILE,
    LIST_DIR,
    LIST_MAX_ENTRIES,
    READ_FILE,
    READ_MAX_BYTES,
    READ_MAX_LINES,
    WRITE_FILE,
    WRITE_MAX_BYTES,
    diff_detail,
    diff_stat,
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
    by_name = {tool.name: tool for tool in fs_tools(tr)}

    def pick(name: str) -> Tool:
        return by_name[name]

    return pick


def test_names_are_the_four_of_the_spec() -> None:
    # Assert: имена из §7 — их цитируют лог, экспорт и ADR, менять их нельзя
    assert [LIST_DIR, READ_FILE, WRITE_FILE, EDIT_FILE] == [
        "list_dir",
        "read_file",
        "write_file",
        "edit_file",
    ]


def test_list_dir_marks_folders_and_counts_entries(ctx, tools) -> None:
    # Arrange
    (ctx.sandbox / "src").mkdir()
    (ctx.sandbox / "README.md").write_text("привет\n", encoding="utf-8")

    # Act
    result = tools(LIST_DIR).run({"path": "."}, ctx)

    # Assert: каталог со слэшем, сводка считает записи словами (§8, п. 5)
    assert "src/" in result.output
    assert "README.md" in result.output
    assert result.summary == "Показано 2 записи"


def test_list_dir_skips_service_folders_and_respects_depth(ctx, tools) -> None:
    # Arrange
    (ctx.sandbox / ".git").mkdir()
    deep = ctx.sandbox / "a" / "b" / "c"
    deep.mkdir(parents=True)
    (deep / "d.txt").write_text("", encoding="utf-8")

    # Act
    shallow = tools(LIST_DIR).run({"path": ".", "depth": 1}, ctx)
    hidden = tools(LIST_DIR).run({"path": ".", "depth": 5}, ctx)

    # Assert
    assert "b/" not in shallow.output
    assert ".git" not in hidden.output


def test_list_dir_caps_at_two_hundred_entries(ctx, tools) -> None:
    # Arrange
    for i in range(LIST_MAX_ENTRIES + 5):
        (ctx.sandbox / f"f{i:03d}.txt").write_text("", encoding="utf-8")

    # Act
    result = tools(LIST_DIR).run({"path": "."}, ctx)

    # Assert: модель обязана видеть, что список неполный (§7)
    assert len(result.output.splitlines()) == LIST_MAX_ENTRIES
    assert result.summary == f"Показаны первые {LIST_MAX_ENTRIES} записей, остальное обрезано"


def test_read_file_returns_the_requested_window(ctx, tools) -> None:
    # Arrange
    body = "\n".join(f"строка {i}" for i in range(1, 301))
    (ctx.sandbox / "big.txt").write_text(body, encoding="utf-8")

    # Act
    result = tools(READ_FILE).run({"path": "big.txt", "start_line": 5, "max_lines": 10}, ctx)

    # Assert
    assert result.output.splitlines() == [f"строка {i}" for i in range(5, 15)]
    assert result.summary == "Строки 5-14 из 300 в big.txt"


def test_read_file_never_exceeds_the_line_and_byte_limits(ctx, tools) -> None:
    # Arrange: файл больше лимита, а модель просит «всё»
    (ctx.sandbox / "long.txt").write_text("x" * 4000 + "\n", encoding="utf-8")

    # Act
    result = tools(READ_FILE).run({"path": "long.txt", "max_lines": 10_000}, ctx)

    # Assert: потолок строк §7 и потолок байтов §7
    assert len(result.output.splitlines()) <= READ_MAX_LINES
    assert len(result.output.encode("utf-8")) <= READ_MAX_BYTES


def test_read_file_refuses_binary_files(ctx, tools) -> None:
    # Arrange
    (ctx.sandbox / "blob.bin").write_bytes(bytes(range(256)))

    # Act / Assert
    with pytest.raises(ToolError) as seen:
        tools(READ_FILE).run({"path": "blob.bin"}, ctx)
    assert seen.value.code == "binary"
    assert seen.value.speak(ctx.tr) == "Файл не текстовый: blob.bin"


def test_read_file_refuses_past_the_end(ctx, tools) -> None:
    # Arrange
    (ctx.sandbox / "two.txt").write_text("a\nb\n", encoding="utf-8")

    # Act / Assert
    with pytest.raises(ToolError) as seen:
        tools(READ_FILE).run({"path": "two.txt", "start_line": 9}, ctx)
    assert seen.value.speak(ctx.tr) == "В two.txt всего 2 строки, запрошена строка 9"


def test_paths_outside_the_sandbox_are_refused_before_any_io(ctx, tools) -> None:
    # Arrange
    (ctx.sandbox.parent / "secret.txt").write_text("секрет", encoding="utf-8")

    # Act / Assert: и через `..`, и абсолютным путём (§7, «безопасность»)
    for raw in ("../secret.txt", str(ctx.sandbox.parent / "secret.txt")):
        with pytest.raises(ToolError) as seen:
            tools(READ_FILE).run({"path": raw}, ctx)
        assert seen.value.code == "validation"
        assert seen.value.speak(ctx.tr).startswith("Файл вне песочницы")


def _link_or_none(link: Path, target: Path) -> bool:
    """Ссылка на каталог: симлинк, а на Windows без прав — junction (§7, ADR-0014)."""
    with contextlib.suppress(OSError):
        link.symlink_to(target, target_is_directory=target.is_dir())
        return True
    try:
        import _winapi  # type: ignore[import-not-found]
    except ImportError:
        return False
    try:
        _winapi.CreateJunction(str(target), str(link))  # type: ignore[attr-defined]
        return True
    except OSError:  # pragma: no cover - зависит от прав машины
        return False


def test_link_outside_the_sandbox_is_still_outside(ctx, tools) -> None:
    # Arrange: ссылка наружу — тот же выход за sandbox, только спрятанный
    outside = ctx.sandbox.parent / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("СОДЕРЖИМОЕ_НАРУЖИ", encoding="utf-8")
    if not _link_or_none(ctx.sandbox / "link", outside):
        pytest.skip("нет прав ни на симлинки, ни на junction")

    # Act / Assert: проверка идёт после realpath (§7)
    with pytest.raises(ToolError) as seen:
        tools(READ_FILE).run({"path": "link/secret.txt"}, ctx)
    assert seen.value.code == "validation"
    # речь не видит содержимое файла — только отказ и путь (§7, §8)
    assert "СОДЕРЖИМОЕ_НАРУЖИ" not in seen.value.speak(ctx.tr)


def test_display_path_uses_forward_slashes_for_speech(ctx) -> None:
    # Act
    shown = display_path(ctx.sandbox / "src" / "app.py", ctx.sandbox)

    # Assert: скринридер не читает «бэкслеш» (§8, п. 5)
    assert shown == "src/app.py" and "\\" not in shown


def test_resolve_in_sandbox_normalizes_relative_paths(sandbox: Path) -> None:
    # Act
    inside = resolve_in_sandbox(Path("a") / ".." / "b.txt", sandbox)

    # Assert
    assert inside == sandbox / "b.txt"


def test_write_file_creates_the_file_and_reports_size(ctx, tools) -> None:
    # Act
    result = tools(WRITE_FILE).run({"path": "notes.md", "content": "# Заметки\n"}, ctx)

    # Assert
    assert (ctx.sandbox / "notes.md").read_text(encoding="utf-8") == "# Заметки\n"
    assert result.summary == "Записано 10 байт в notes.md"


def test_write_file_refuses_more_than_two_hundred_kib(ctx, tools) -> None:
    # Act / Assert: отказ, а не урезанный файл (§7)
    with pytest.raises(ToolError) as seen:
        tools(WRITE_FILE).run({"path": "big.txt", "content": "я" * (WRITE_MAX_BYTES + 1)}, ctx)
    assert seen.value.code == "too_large"
    assert "максимум" in seen.value.speak(ctx.tr)


def test_write_file_outside_sandbox_never_touches_the_disk(ctx, tools) -> None:
    # Act / Assert
    with pytest.raises(ToolError):
        tools(WRITE_FILE).run({"path": "../escaped.txt", "content": "x"}, ctx)
    assert not (ctx.sandbox.parent / "escaped.txt").exists()


def test_edit_file_needs_a_unique_match(ctx, tools) -> None:
    # Arrange
    (ctx.sandbox / "dup.txt").write_text("raz\nraz\ndva\n", encoding="utf-8")

    # Act / Assert: неоднозначно — просим уточнить (§7)
    with pytest.raises(ToolError) as seen:
        tools(EDIT_FILE).run({"path": "dup.txt", "old_string": "raz", "new_string": "un"}, ctx)
    assert seen.value.code == "validation"
    assert "несколько совпадений" in seen.value.speak(ctx.tr)

    # Act: `replace_all` снимает неоднозначность
    result = tools(EDIT_FILE).run(
        {"path": "dup.txt", "old_string": "raz", "new_string": "un", "replace_all": True}, ctx
    )
    assert result.summary == "Изменено в dup.txt: совпадений 2"


def test_edit_file_refuses_missing_text_and_empty_fragment(ctx, tools) -> None:
    # Arrange
    (ctx.sandbox / "one.txt").write_text("текст", encoding="utf-8")

    # Act / Assert
    with pytest.raises(ToolError) as missing:
        tools(EDIT_FILE).run({"path": "one.txt", "old_string": "нет", "new_string": "x"}, ctx)
    assert missing.value.speak(ctx.tr) == "В one.txt нет такого фрагмента"

    with pytest.raises(ToolError) as empty:
        tools(EDIT_FILE).run({"path": "one.txt", "old_string": "", "new_string": "x"}, ctx)
    assert empty.value.speak(ctx.tr) == "Пустой фрагмент для замены"


# --- diff: цифры, слова и «объясни» -----------------------------------------


def test_diff_stat_counts_only_real_changes() -> None:
    # Act
    stat = diff_stat("a\nb\nc\n", "a\nB\nc\nd\n", path="f.txt")

    # Assert: заголовки `+++`/`---` в счётчик не входят
    assert (stat.added, stat.removed) == (2, 1)
    assert stat.lines[0].startswith("--- a/f.txt")


def test_diff_detail_is_the_golden_phrase_of_8_2(tr: Translator) -> None:
    # Act
    detail = diff_detail(tr, diff_stat("a\nb\nc\n", "a\nX\nY\nZ\nc\n"))

    # Assert: ровно строка §7/§8.2 — цифры словами там, где их читает речь
    assert detail == "добавлено 3 строки, удалено 1"


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("a\n", "a\nb\n", "добавлено 1 строка"),
        ("a\nb\n", "a\n", "удалено 1"),
        ("a\n", "a\n", "без изменений"),
    ],
)
def test_diff_detail_phrases(tr: Translator, old: str, new: str, expected: str) -> None:
    # Act / Assert
    assert diff_detail(tr, diff_stat(old, new)) == expected


def test_explain_diff_is_capped_for_speech() -> None:
    # Arrange: правка на тысячу строк не станет тысячей реплик
    old = "".join(f"строка {i}\n" for i in range(1000))
    new = "".join(f"изменено {i}\n" for i in range(1000))

    # Act
    stat = diff_stat(old, new)

    # Assert
    assert len(stat.lines) == DIFF_MAX_LINES


def test_write_and_edit_previews_carry_title_and_diff(ctx, tools) -> None:
    # Arrange
    (ctx.sandbox / "src").mkdir()
    (ctx.sandbox / "src" / "app.py").write_text("one\ntwo\nthree\n", encoding="utf-8")

    # Act
    draft = tools(EDIT_FILE).preview(  # type: ignore[misc]
        {"path": "src/app.py", "old_string": "two", "new_string": "2\n3"}, ctx
    )

    # Assert: §8.2 требует «Изменить файл src/app.py» + diff, и строки diff для «объясни»
    assert draft.kind == "edit"
    assert draft.title == "Изменить файл src/app.py"
    assert draft.detail == "добавлено 2 строки, удалено 1"
    assert any(line.startswith("+") for line in draft.lines)


def test_preview_of_a_new_file_says_it_is_new(ctx, tools) -> None:
    # Act
    draft = tools(WRITE_FILE).preview(  # type: ignore[misc]
        {"path": "brand.md", "content": "раз\nдва\n"}, ctx
    )

    # Assert
    assert draft.title == "Изменить файл brand.md"
    assert draft.detail == "добавлено 2 строки"
    assert draft.remember == ""  # запоминание — только у web_fetch (§7)
