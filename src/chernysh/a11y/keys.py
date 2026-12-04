"""Карта клавиш и slash-команд — единый источник (ТЗ §9).

CLI, Web и TUI берут действия отсюда, поэтому справка ``F1``, `GET /api/keys`
(Ф3) и ``docs/keys.md`` не могут разойтись: §9 требует ровно один источник.
Модуль не знает ни про терминал, ни про HTTP — только «какое действие какими
клавишами доступно на какой поверхности».

Три решения, которые стоит видеть в коде, а не выводить из таблицы:

* ``Enter`` не отправляет в Web: там многострочное поле, отправляет
  ``Ctrl+Enter`` (§9, скобка в первой строке таблицы). Поэтому поверхности
  перечислены у каждой клавиши отдельно, а не у действия целиком.
* Подсказки берутся из каталога i18n (:attr:`Binding.hint`), а не написаны
  здесь: справка озвучивается на текущей локали (§17.5), и на ``en`` она обязана
  быть такой же полной, как на ``ru`` (проверяется тестом).
* Сочетания, которые перехватывают NVDA, Orca и окружение, запрещены (§9
  «Конфликты»); список и проверка — :data:`FORBIDDEN_PREFIXES`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from chernysh.i18n import Translator

#: где работает клавиша (§9: колонки CLI / Web / TUI)
Surface = Literal["cli", "web", "tui"]

#: порядок колонок таблицы — он же порядок проверки в тестах
SURFACES: tuple[Surface, ...] = ("cli", "web", "tui")

#: все поверхности — константа, чтобы таблица ниже не пестрела кортежами
EVERYWHERE: tuple[Surface, ...] = ("cli", "web", "tui")

#: только графический фронтенд: там есть панели и фокус (§10)
VISUAL: tuple[Surface, ...] = ("web", "tui")

#: сочетания, которые трогать нельзя (§9 «Конфликты»)
FORBIDDEN_PREFIXES: tuple[str, ...] = ("NVDA+", "Orca+", "Ctrl+Alt+")


class Action(StrEnum):
    """Действие — единица карты. Фронтенды вызывают по нему, не по клавише."""

    SEND = "send"
    STOP = "stop"
    HELP = "help"
    REPEAT = "repeat"
    COPY = "copy"
    PROVIDERS = "providers"
    NEXT_PANE = "next-pane"
    PREV_PANE = "prev-pane"
    PANE_DIALOGS = "pane-dialogs"
    PANE_DIALOG = "pane-dialog"
    PANE_TRACE = "pane-trace"
    PANE_ANSWER = "pane-answer"
    SPEECH_SOURCE = "speech-source"
    VERBOSITY = "verbosity"
    EXPLAIN = "explain"
    NEW_DIALOG = "new-dialog"
    SAVE = "save"
    SESSIONS = "sessions"
    PALETTE = "palette"
    STATUS = "status"
    #: без клавиши: есть только как `/quit` (обрывается на середине фразы)
    QUIT = "quit"
    #: без клавиши: `/key` — показать имя клавиши (помогает выучить карту)
    SHOW_KEY = "show-key"
    #: без клавиши: `/tools` — какие инструменты включены (§7, Ф2)
    TOOLS = "tools"
    #: без клавиши: `/allow` — одобрить инструмент на весь диалог (§7)
    ALLOW = "allow"
    #: без клавиши: `/deny` — отобрать разрешение (§7)
    DENY = "deny"


class Key(StrEnum):
    """Клавиши §9 в том виде, в каком их печатает справка."""

    ENTER = "Enter"
    CTRL_ENTER = "Ctrl+Enter"
    ESC = "Esc"
    F1 = "F1"
    CTRL_SLASH = "Ctrl+/"
    F2 = "F2"
    F3 = "F3"
    F4 = "F4"
    F6 = "F6"
    SHIFT_F6 = "Shift+F6"
    ALT_1 = "Alt+1"
    ALT_2 = "Alt+2"
    ALT_3 = "Alt+3"
    ALT_4 = "Alt+4"
    F7 = "F7"
    F8 = "F8"
    F9 = "F9"
    CTRL_N = "Ctrl+N"
    CTRL_S = "Ctrl+S"
    CTRL_L = "Ctrl+L"
    CTRL_P = "Ctrl+P"
    CTRL_SHIFT_S = "Ctrl+Shift+S"


#: так же разрешается ввод клавиатуры: имя → каноническая клавиша
KEY_ALIASES: dict[str, Key] = {
    "return": Key.ENTER,
    "escape": Key.ESC,
    "ctrl+slash": Key.CTRL_SLASH,
}


@dataclass(frozen=True, slots=True)
class Bind:
    """Одна клавиша действия на перечисленных поверхностях."""

    key: Key
    surfaces: tuple[Surface, ...] = EVERYWHERE


@dataclass(frozen=True, slots=True)
class Binding:
    """Строка §9: действие, его клавиши, подсказка и slash-эквивалент."""

    action: Action
    hint: str
    binds: tuple[Bind, ...]
    cmd: str = ""


@dataclass(frozen=True, slots=True)
class Command:
    """Slash-команда §9: `name` + шаблоны аргументов + то же действие."""

    name: str
    hint: str
    action: Action | None = None
    args: str = ""

    @property
    def usage(self) -> str:
        """Как команду печатают: `/save md|txt|html`."""
        return f"/{self.name} {self.args}" if self.args else f"/{self.name}"


KEYMAP: tuple[Binding, ...] = (
    Binding(
        Action.SEND,
        "speech.hint.send",
        (Bind(Key.ENTER, ("cli", "tui")), Bind(Key.CTRL_ENTER)),
    ),
    Binding(Action.STOP, "speech.hint.stop", (Bind(Key.ESC),), "/stop"),
    Binding(Action.HELP, "speech.hint.help", (Bind(Key.F1), Bind(Key.CTRL_SLASH)), "/help"),
    Binding(Action.REPEAT, "speech.hint.repeat", (Bind(Key.F2),), "/repeat"),
    Binding(Action.COPY, "speech.hint.copy", (Bind(Key.F3),)),
    Binding(Action.PROVIDERS, "speech.hint.providers", (Bind(Key.F4),), "/model X"),
    Binding(Action.NEXT_PANE, "speech.hint.next_pane", (Bind(Key.F6, VISUAL),)),
    Binding(Action.PREV_PANE, "speech.hint.prev_pane", (Bind(Key.SHIFT_F6, VISUAL),)),
    Binding(
        Action.PANE_DIALOGS,
        "speech.hint.pane_dialogs",
        (Bind(Key.ALT_1, VISUAL),),
    ),
    Binding(Action.PANE_DIALOG, "speech.hint.pane_dialog", (Bind(Key.ALT_2, VISUAL),)),
    Binding(Action.PANE_TRACE, "speech.hint.pane_trace", (Bind(Key.ALT_3, VISUAL),)),
    Binding(Action.PANE_ANSWER, "speech.hint.pane_answer", (Bind(Key.ALT_4, VISUAL),)),
    Binding(
        Action.SPEECH_SOURCE,
        "speech.hint.speech_source",
        (Bind(Key.F7),),
        "/speak on|off|answer|trace",
    ),
    Binding(
        Action.VERBOSITY,
        "speech.hint.verbosity",
        (Bind(Key.F8),),
        "/verbosity brief|normal|detailed",
    ),
    Binding(Action.EXPLAIN, "speech.hint.explain", (Bind(Key.F9),), "/explain"),
    Binding(Action.NEW_DIALOG, "speech.hint.new_dialog", (Bind(Key.CTRL_N),), "/new"),
    Binding(Action.SAVE, "speech.hint.save", (Bind(Key.CTRL_S),), "/save md|txt|html"),
    Binding(Action.SESSIONS, "speech.hint.sessions", (Bind(Key.CTRL_L),), "/sessions"),
    Binding(Action.PALETTE, "speech.hint.palette", (Bind(Key.CTRL_P, VISUAL),)),
    Binding(Action.STATUS, "speech.hint.status", (Bind(Key.CTRL_SHIFT_S),), "/status"),
    Binding(Action.QUIT, "speech.hint.quit", ()),
    Binding(Action.SHOW_KEY, "speech.hint.show_key", ()),
    # Ф2 (§7): подтверждения читаются как обычная строка ввода, поэтому у этих
    # действий нет клавиш — только команды. §9 их не задаёт: карта растёт от §7.
    Binding(Action.TOOLS, "speech.hint.tools", ()),
    Binding(Action.ALLOW, "speech.hint.allow", ()),
    Binding(Action.DENY, "speech.hint.deny", ()),
)

CMDS: tuple[Command, ...] = (
    Command("help", "speech.cmd.help", Action.HELP),
    Command("new", "speech.cmd.new", Action.NEW_DIALOG),
    Command("sessions", "speech.cmd.sessions", Action.SESSIONS),
    Command("open", "speech.cmd.open", Action.SESSIONS, "N"),
    Command("model", "speech.cmd.model", Action.PROVIDERS, "X"),
    Command("provider", "speech.cmd.provider", Action.PROVIDERS, "X"),
    Command("stop", "speech.cmd.stop", Action.STOP),
    Command("repeat", "speech.cmd.repeat", Action.REPEAT),
    Command("save", "speech.cmd.save", Action.SAVE, "md|txt|html"),
    Command("speak", "speech.cmd.speak", Action.SPEECH_SOURCE, "on|off|answer|trace"),
    Command("verbosity", "speech.cmd.verbosity", Action.VERBOSITY, "brief|normal|detailed"),
    Command("explain", "speech.cmd.explain", Action.EXPLAIN),
    Command("status", "speech.cmd.status", Action.STATUS),
    Command("key", "speech.cmd.key", Action.SHOW_KEY),
    Command("tools", "speech.cmd.tools", Action.TOOLS),
    Command("allow", "speech.cmd.allow", Action.ALLOW, "name"),
    Command("deny", "speech.cmd.deny", Action.DENY, "name"),
    Command("quit", "speech.cmd.quit", Action.QUIT),
)

_BY_ACTION: dict[Action, Binding] = {b.action: b for b in KEYMAP}

_CHECK = "✔"


# --- запросы -----------------------------------------------------------------


def bindings() -> tuple[Binding, ...]:
    """Все строки карты в порядке §9."""
    return KEYMAP


def commands() -> tuple[Command, ...]:
    """Slash-команды в порядке §9."""
    return CMDS


def get(action: Action) -> Binding:
    """Строка карты для действия."""
    return _BY_ACTION[action]


def hint(action: Action, tr: Translator) -> str:
    """Подсказка действия на локали справки."""
    return tr.t(_BY_ACTION[action].hint)


def keys_for(action: Action, surface: Surface | None = None) -> tuple[Key, ...]:
    """Клавиши действия; с ``surface`` — только работающие на этой поверхности."""
    return tuple(
        b.key for b in _BY_ACTION[action].binds if surface is None or surface in b.surfaces
    )


def works_on(action: Action, surface: Surface) -> bool:
    """Доступно ли действие клавиатурой на этой поверхности (§11)."""
    return bool(keys_for(action, surface))


def resolve(key: str, surface: Surface = "cli") -> Action | None:
    """Клавишный ввод → действие; ``None`` — клавиша свободна или не там нажата.

    Принимает и каноническое имя (``Ctrl+Shift+S``), и то, что приходит от
    терминала (``ctrl+shift+s``); ``escape`` и ``return`` — синонимы.
    """
    want = normalize(key)
    if want is None:
        return None
    for binding in KEYMAP:
        for bind in binding.binds:
            if bind.key.value.lower() == want and surface in bind.surfaces:
                return binding.action
    return None


def resolve_cmd(line: str) -> tuple[Command, tuple[str, ...]] | None:
    """Строка вида `/speak off` → (команда, аргументы); ``None`` — не команда."""
    parts = line.strip().split()
    if not parts or not parts[0].startswith("/"):
        return None
    name = parts[0][1:].lower()
    for command in CMDS:
        if command.name == name:
            return command, tuple(parts[1:])
    return None


def normalize(key: str) -> str | None:
    """Ввод клавиатуры к нижнему регистру и каноническому порядку модификаторов."""
    raw = key.strip().lower().replace(" ", "")
    if raw in KEY_ALIASES:
        return KEY_ALIASES[raw].value.lower()
    modifiers = [part for part in raw.split("+")[:-1] if part in ("ctrl", "alt", "shift")]
    base = raw.rsplit("+", 1)[-1]
    if not base:
        return None
    order = {"ctrl": 0, "alt": 1, "shift": 2}
    ordered = "+".join(sorted(modifiers, key=order.__getitem__))
    return f"{ordered}+{base}" if ordered else base


# --- вывод -------------------------------------------------------------------


def help_lines(surface: Surface, tr: Translator) -> tuple[str, ...]:
    """Строки справки ``F1`` — их же озвучивает речь (§9, §11).

    Показываются только действия, доступные на этой поверхности: в CLI нет
    панелей, и перечислять их значило бы учить несуществующему.
    """
    lines = [tr.t("speech.hint.keys")]
    for binding in KEYMAP:
        keys = keys_for(binding.action, surface)
        if keys:
            pressed = " / ".join(key.value for key in keys)
            lines.append(f"{pressed} — {tr.t(binding.hint)}")
    lines.append(tr.t("speech.hint.commands"))
    lines.extend(f"{command.usage} — {tr.t(command.hint)}" for command in CMDS)
    return tuple(lines)


def _cell(text: str) -> str:
    """Текст ячейки markdown: вертикальная черта аргументов не должна рвать таблицу."""
    return text.replace("|", "\\|")


def markdown() -> str:
    """``docs/keys.md`` — таблицы §9, собранные из этого модуля.

    Пишет :func:`scripts.gen_keys.main`, а тест сверяет результат с файлом:
    карта и документация расходятся ровно тогда, когда кто-то поправил только
    одно из двух. Подсказки берутся из русского каталога — документ для людей,
    а не для машин.
    """
    from chernysh.i18n import translator

    tr = translator("ru")
    lines = [
        "# Карта клавиш и команд",
        "",
        "Собрано `scripts/gen_keys.py` из `src/chernysh/a11y/keys.py` — единого",
        "источника по ТЗ §9. Правки вносятся туда: файл ниже перезаписывается, свои",
        "строки в нём теряются.",
        "",
        "Галочки — по клавишам. Действие доступно на поверхности, если там работает",
        "хотя бы одна его клавиша: «отправить» в Web есть, но по `Ctrl+Enter`,",
        "поэтому у строки `Enter` в колонке Web стоит прочерк.",
        "",
        "## Клавиши",
        "",
        "| Клавиша | Действие | CLI | Web | TUI |",
        "|---|---|:-:|:-:|:-:|",
    ]
    for binding in KEYMAP:
        if not binding.binds:
            continue
        for bind in binding.binds:
            marks = "".join(f" {_CHECK if s in bind.surfaces else '—'} |" for s in SURFACES)
            lines.append(f"| `{bind.key.value}` | {tr.t(binding.hint)} |{marks}")
    lines += [
        "",
        "## Slash-команды",
        "",
        "Автодополнение и озвучка подсказки — обязательны (§9).",
        "",
        "| Команда | Что делает |",
        "|---|---|",
    ]
    lines += [f"| `{_cell(command.usage)}` | {tr.t(command.hint)} |" for command in CMDS]
    lines += [
        "",
        "## Конфликты",
        "",
        "Сочетания, которые перехватывают программы чтения с экрана и окружение,",
        "в карте не используются: "
        + ", ".join(f"`{prefix}…`" for prefix in FORBIDDEN_PREFIXES)
        + ".",
        "",
    ]
    return "\n".join(lines)


__all__ = [
    "CMDS",
    "EVERYWHERE",
    "FORBIDDEN_PREFIXES",
    "KEYMAP",
    "KEY_ALIASES",
    "SURFACES",
    "VISUAL",
    "Action",
    "Bind",
    "Binding",
    "Command",
    "Key",
    "Surface",
    "get",
    "help_lines",
    "hint",
    "keys_for",
    "markdown",
    "normalize",
    "resolve",
    "resolve_cmd",
    "works_on",
]
