"""Карта клавиш §9: один источник, её покрытие, подсказки и `docs/keys.md`.

Модуль `a11y/keys.py` — единственный список клавиш для CLI, Web и TUI. Тесты
держат три вещи: соответствие таблице §9, пригодность строк для озвучки (у
каждого действия есть подсказка на обеих локалях) и совпадение `docs/keys.md`
с картой — иначе справка приложения и документация расходятся молча.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from chernysh.a11y.keys import (
    CMDS,
    FORBIDDEN_PREFIXES,
    KEYMAP,
    Action,
    Command,
    Key,
    Surface,
    bindings,
    commands,
    get,
    help_lines,
    hint,
    keys_for,
    markdown,
    normalize,
    resolve,
    resolve_cmd,
    works_on,
)
from chernysh.i18n import CATALOGS, translator

#: строки таблицы §9: клавиша, действие, доступность (CLI, Web, TUI)
TZ_ROWS: tuple[tuple[str, Action, tuple[bool, bool, bool]], ...] = (
    ("Enter", Action.SEND, (True, False, True)),
    ("Ctrl+Enter", Action.SEND, (True, True, True)),
    ("Esc", Action.STOP, (True, True, True)),
    ("F1", Action.HELP, (True, True, True)),
    ("Ctrl+/", Action.HELP, (True, True, True)),
    ("F2", Action.REPEAT, (True, True, True)),
    ("F3", Action.COPY, (True, True, True)),
    ("F4", Action.PROVIDERS, (True, True, True)),
    ("F6", Action.NEXT_PANE, (False, True, True)),
    ("Shift+F6", Action.PREV_PANE, (False, True, True)),
    ("Alt+1", Action.PANE_DIALOGS, (False, True, True)),
    ("Alt+2", Action.PANE_DIALOG, (False, True, True)),
    ("Alt+3", Action.PANE_TRACE, (False, True, True)),
    ("Alt+4", Action.PANE_ANSWER, (False, True, True)),
    ("F7", Action.SPEECH_SOURCE, (True, True, True)),
    ("F8", Action.VERBOSITY, (True, True, True)),
    ("F9", Action.EXPLAIN, (True, True, True)),
    ("Ctrl+N", Action.NEW_DIALOG, (True, True, True)),
    ("Ctrl+S", Action.SAVE, (True, True, True)),
    ("Ctrl+L", Action.SESSIONS, (True, True, True)),
    ("Ctrl+P", Action.PALETTE, (False, True, True)),
    ("Ctrl+Shift+S", Action.STATUS, (True, True, True)),
)

#: список slash-команд §9 — ровно он, без лишних и без пропущенных
TZ_CMDS = (
    "/help",
    "/new",
    "/sessions",
    "/open N",
    "/model X",
    "/provider X",
    "/stop",
    "/repeat",
    "/save md|txt|html",
    "/speak on|off|answer|trace",
    "/verbosity brief|normal|detailed",
    "/explain",
    "/status",
    "/key",
    # Ф2 (§7): управление разрешениями инструментов — вне таблицы §9
    "/tools",
    "/allow name",
    "/deny name",
    "/quit",
)


def test_map_covers_every_row_of_the_table() -> None:
    # Arrange: каждое действие таблицы должно стоять в карте одной строкой
    actions = {action for _, action, _ in TZ_ROWS}

    # Act / Assert
    assert {b.action for b in bindings()} >= actions
    assert len(bindings()) == len({b.action for b in bindings()})


@pytest.mark.parametrize(("label", "action", "surfaces"), TZ_ROWS)
def test_key_works_where_the_table_says(
    label: str,
    action: Action,
    surfaces: tuple[bool, bool, bool],
) -> None:
    # Act: колонки §9 относятся к конкретной клавише, не к действию целиком
    bind = next(b for b in get(action).binds if b.key == Key(label))
    got = tuple(surface in bind.surfaces for surface in ("cli", "web", "tui"))

    # Assert
    assert got == surfaces, label
    assert Key(label) in keys_for(action), label


def test_send_is_available_on_web_even_though_enter_is_not() -> None:
    # Act / Assert: §9 помечает «отправить» доступным в web — там работает
    # Ctrl+Enter, а Enter переводит строку в многострочном поле
    assert Key.ENTER not in keys_for(Action.SEND, "web")
    assert works_on(Action.SEND, "web")


@pytest.mark.parametrize("surface", ["web", "tui"])
def test_panel_actions_need_a_visual_frontend(surface: Surface) -> None:
    # Act / Assert: клавиши панелей и палитры есть только там, где панели есть
    assert keys_for(Action.NEXT_PANE, surface)
    assert not keys_for(Action.NEXT_PANE, "cli")
    assert not keys_for(Action.PALETTE, "cli")


def test_every_action_but_the_keyless_ones_has_a_key() -> None:
    # Act: QUIT, SHOW_KEY и команды Ф2 клавиш не имеют — только ввод и палитра
    keyless = {Action.QUIT, Action.SHOW_KEY, Action.TOOLS, Action.ALLOW, Action.DENY}

    # Assert
    for binding in KEYMAP:
        assert bool(binding.binds) == (binding.action not in keyless), binding.action


def test_no_forbidden_combination_is_used() -> None:
    # Act / Assert: §9 запрещает перехваченные окружением сочетания
    for key in Key:
        for prefix in FORBIDDEN_PREFIXES:
            assert not key.value.startswith(prefix), key


@pytest.mark.parametrize(
    ("raw", "action"),
    [
        ("F1", Action.HELP),
        ("f1", Action.HELP),
        ("  Ctrl+Shift+S  ", Action.STATUS),
        ("ctrl+shift+s", Action.STATUS),
        ("shift+ctrl+s", Action.STATUS),
        ("Escape", Action.STOP),
        ("Return", Action.SEND),
        ("Ctrl+Slash", Action.HELP),
    ],
)
def test_resolution_accepts_variants_of_the_same_key(raw: str, action: Action) -> None:
    # Act / Assert
    assert resolve(raw) == action


@pytest.mark.parametrize(
    ("raw", "surface"),
    [("F6", "cli"), ("Ctrl+P", "cli"), ("Alt+2", "cli"), ("Enter", "web")],
)
def test_keys_of_other_surfaces_stay_free(raw: str, surface: Surface) -> None:
    # Act / Assert: свободная клавиша не должна запускать действие наугад
    assert resolve(raw, surface) is None


def test_unknown_key_resolves_to_nothing() -> None:
    # Act / Assert
    assert resolve("Ctrl+Alt+T") is None
    assert normalize("+") is None


@pytest.mark.parametrize(
    ("line", "name", "args"),
    [
        ("/help", "help", ()),
        ("/speak off", "speak", ("off",)),
        ("/save  md ", "save", ("md",)),
        ("/open 12", "open", ("12",)),
    ],
)
def test_slash_line_becomes_command_and_args(line: str, name: str, args: tuple[str, ...]) -> None:
    # Act
    got = resolve_cmd(line)

    # Assert
    assert got is not None
    assert (got[0].name, got[1]) == (name, args)


@pytest.mark.parametrize("line", ["привет", "", "help", "/nosuchcmd"])
def test_ordinary_text_is_not_a_command(line: str) -> None:
    # Act / Assert: черновик пользователя не превращается в команду
    assert resolve_cmd(line) is None


def test_command_list_matches_the_table() -> None:
    # Act / Assert: порядок и набор команд §9
    assert tuple(c.usage for c in CMDS) == TZ_CMDS


def test_commands_point_at_real_actions() -> None:
    # Act / Assert: `/help` ведёт туда же, куда F1
    for command in commands():
        if command.action is not None:
            assert get(command.action) is not None
        assert command.name == command.name.lower()


def test_slash_equivalents_resolve_back_to_the_action() -> None:
    # Act / Assert: строка «cmd» из карты — настоящая команда
    for binding in KEYMAP:
        if binding.cmd:
            name = binding.cmd.split()[0]
            found = resolve_cmd(name)
            assert found is not None, binding.cmd
            assert found[0].action in (None, binding.action)


@pytest.mark.parametrize("locale", ["ru", "en"])
def test_hints_are_voicable_in_both_catalogs(locale: str) -> None:
    # Act / Assert: ни одна подсказка не должна озвучиваться на чужом языке
    catalog = CATALOGS[locale]
    for binding in KEYMAP:
        assert catalog.get(binding.hint), binding.hint
    for command in CMDS:
        assert catalog.get(command.hint), command.hint


def test_help_lists_only_what_the_surface_can_do() -> None:
    # Arrange
    tr = translator("ru")

    # Act
    cli = "\n".join(help_lines("cli", tr))
    web = "\n".join(help_lines("web", tr))

    # Assert
    assert "F1" in cli and "/quit" in cli
    assert "F6" not in cli
    assert "F6" in web and "Ctrl+P" in web


def test_help_header_and_commands_are_translated() -> None:
    # Act
    en = help_lines("cli", translator("en"))

    # Assert: заголовки секций берутся из каталога, а не пишутся в коде
    assert en[0] == "Keys:"
    assert any("every command and key" in line for line in en)


def test_markdown_tables_are_well_formed() -> None:
    # Act: подсчёт колонок по неэкранированным трубам
    widths = {
        len(re.split(r"(?<!\\)\|", line)) - 2
        for line in markdown().splitlines()
        if line.startswith("|")
    }

    # Assert: аргументы вида `md\|txt\|html` не ломают сетку; §9 даёт две таблицы
    assert widths == {2, 5}


def test_keys_doc_matches_the_map(tmp_path: Path) -> None:
    # Arrange
    doc = Path(__file__).resolve().parents[1] / "docs" / "keys.md"

    # Act / Assert
    assert doc.read_text(encoding="utf-8") == markdown()


def test_generator_reports_no_drift() -> None:
    # Act
    root = Path(__file__).resolve().parents[1]
    script = root / "scripts" / "gen_keys.py"
    result = subprocess.run(
        [sys.executable, str(script), "--check"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    # Assert
    assert result.returncode == 0, result.stderr


def test_generator_status_survives_an_oem_console() -> None:
    """Кодовая страница консоли не превращает статус в кракозябры (ТЗ §11, §16)."""

    # Arrange: PYTHONIOENCODING имитирует OEM-страницу Windows до `reconfigure`
    root = Path(__file__).resolve().parents[1]
    script = root / "scripts" / "gen_keys.py"
    result = subprocess.run(
        [sys.executable, str(script)],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "cp1251"},
        check=False,
    )

    # Act / Assert: байты вывода — валидная кириллица, без `\ufffd`
    assert "\ufffd" not in result.stdout, result.stdout
    assert "готово" in result.stdout, result.stdout


def test_binding_of_action_is_found_by_name() -> None:
    # Act / Assert
    assert get(Action.SPEECH_SOURCE).cmd.startswith("/speak")
    assert isinstance(get(Action.SEND), type(KEYMAP[0]))
    assert isinstance(CMDS[0], Command)


def test_hint_helper_uses_the_translator() -> None:
    # Act / Assert
    assert hint(Action.STOP, translator("en")) == (
        "stop generation and speech; in a confirmation, answer no"
    )
