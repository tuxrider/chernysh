"""Инструменты в чате (ТЗ §7, §11): подтверждение вводом, `/tools`, `/allow`.

Сеть — заглушка, речь — журнал, ввод — скрипт. Песочница в `tmp_path`: файлы
тестов не появляются нигде кроме неё, а `run_shell` в этих тестах не запускается
(везде ответ «нет»), кроме случая, где проверяется сам отказ.
"""

from __future__ import annotations

from typing import Any

from chernysh.core.provider import Delta, Finish, ToolCall, ToolCallEvent
from chernysh.core.tools import ApprovalRequest
from chernysh.frontends.cli import Chat
from chernysh.i18n import translator
from tests.helpers import run
from tests.test_agent import StubProvider
from tests.test_cli_chat import (
    RU,
    PressedObserver,
    QuietObserver,
    ScriptReader,
    make_chat,
)

TOOL_NAMES = (
    "list_dir",
    "read_file",
    "write_file",
    "edit_file",
    "search",
    "run_shell",
    "web_fetch",
)


def tool_chat(
    tmp_path: Any,
    script: list[list[Any]],
    *,
    lines: list[str],
    approve: str = "writes",
    escape: Any = None,
) -> tuple[Chat, StubProvider, Any, ScriptReader]:
    """Чат с включёнными инструментами; `script` — ленты провайдера по кругам."""
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir(exist_ok=True)
    chat, provider, out, reader = make_chat(
        tmp_path,
        [],
        lines=lines,
        escape=escape or QuietObserver(),
        tools=True,
        script=script,
    )
    chat.enable_tools(sandbox=sandbox, approve=approve)
    return chat, provider, out, reader


def asked(reader: ScriptReader) -> int:
    """Сколько раз чат спросил что-то кроме реплики: вопрос подтверждения (§7)."""
    prompt = translator(RU).t("cli.prompt")
    return sum(1 for line in reader.prompts if line != prompt)


def tool_round(name: str, **arguments: Any) -> list[Any]:
    """Лента «модель зовёт инструмент»."""
    return [
        ToolCallEvent(call=ToolCall(id="c1", name=name, arguments=arguments)),
        Finish(reason="tool_calls"),
    ]


def answer_round(text: str) -> list[Any]:
    """Лента «модель отвечает текстом»."""
    return [Delta(text=text), Finish()]


def tool_names_of(request: Any) -> list[str]:
    """Имена инструментов в запросе модели (сообщения с ролью `tool`)."""
    return [message.name or "" for message in request.messages if message.role == "tool"]


def test_read_only_tool_runs_without_a_question(tmp_path: Any) -> None:
    # Arrange: чтение песочницы подтверждения не просит (§7)
    chat, provider, out, reader = tool_chat(
        tmp_path,
        [tool_round("list_dir", path="."), answer_round("Пусто")],
        lines=["посмотри файлы"],
    )

    # Act
    run(chat.handle("посмотри файлы"))

    # Assert: результат инструмента ушёл во второй запрос, спросить не успели
    assert asked(reader) == 0
    assert tool_names_of(provider.requests[1]) == ["list_dir"]
    assert "Пусто" in out.getvalue()


def test_write_tool_asks_and_no_keeps_the_disk_clean(tmp_path: Any) -> None:
    # Arrange
    chat, provider, out, reader = tool_chat(
        tmp_path,
        [tool_round("write_file", path="a.txt", content="привет"), answer_round("Отменили")],
        lines=["нет"],
    )

    # Act
    run(chat.handle("запиши файл"))

    # Assert: вопрос называет файл, файла нет, модель всё равно ответила
    assert asked(reader) == 1
    assert "a.txt" in out.getvalue()
    assert not (tmp_path / "sandbox" / "a.txt").exists()
    assert tool_names_of(provider.requests[1]) == ["write_file"]
    assert "Отменили" in out.getvalue()


def test_refusal_is_recorded_as_two_events(tmp_path: Any) -> None:
    # Arrange: §3 — отказ остаётся и в `approval_result`, и в `tool_result`
    chat, _, _, _ = tool_chat(
        tmp_path,
        [tool_round("write_file", path="a.txt", content="x"), answer_round("ок")],
        lines=["нет"],
    )

    # Act
    run(chat.handle("запиши"))
    types = chat.agent.bus.types()
    stored = {row["type"] for row in chat.sessions.events(chat._session)}

    # Assert: оба события были и в шине, и в истории (§6.3)
    assert "approval_result" in types and "tool_result" in types
    assert {"approval_result", "tool_result"} <= stored


def test_denied_tool_result_says_so_to_the_model(tmp_path: Any) -> None:
    # Arrange: модель должна получить отказ текстом, а не молчание
    chat, provider, _, _ = tool_chat(
        tmp_path,
        [tool_round("write_file", path="a.txt", content="x"), answer_round("ок")],
        lines=["нет"],
    )

    # Act
    run(chat.handle("запиши"))
    denied = [m for m in provider.requests[1].messages if m.role == "tool"]

    # Assert: отказ дошёл до модели подписанным и текстом
    assert denied and denied[0].name == "write_file"
    assert denied[0].content.strip()


def test_yes_makes_the_write_happen(tmp_path: Any) -> None:
    # Arrange
    chat, _, out, reader = tool_chat(
        tmp_path,
        [tool_round("write_file", path="a.txt", content="привет"), answer_round("Записал")],
        lines=["да"],
    )

    # Act
    run(chat.handle("запиши файл"))

    # Assert
    assert asked(reader) == 1
    assert (tmp_path / "sandbox" / "a.txt").read_text(encoding="utf-8") == "привет"
    assert "Записал" in out.getvalue()


def test_escape_at_the_question_answers_no(tmp_path: Any) -> None:
    """§9: Escape на вопросе — «нет», и строку ввода читаем не обязаны.

    Раньше проверка гоняла весь ход с «всегда нажатым» наблюдателем: на быстрой
    машине цикл успевал ответить, на медленной — Escape сбивал ход целиком, и
    вывод оказывался пустым (так и упало окно Windows в CI). Проверяется то, что
    заявлено: поведение самого вопроса, без гонки со стримом.
    """
    # Arrange
    chat, _, _, reader = tool_chat(
        tmp_path, [tool_round("write_file", path="a.txt", content="x")], lines=["не важно"]
    )
    chat._observer = PressedObserver()
    request = ApprovalRequest(
        id="ap1", kind="write", title="Изменить файл a.txt", detail="добавлено 1 строка"
    )

    # Act
    answer = chat._approve(request)

    # Assert: отказ, строку не читали, файла нет на диске
    assert answer == "no"
    assert asked(reader) == 0
    assert not (tmp_path / "sandbox" / "a.txt").exists()


def test_unknown_answer_explains_and_asks_again(tmp_path: Any) -> None:
    # Arrange: непонятное слово = «объясни» (§7); файл есть, иначе diff не построить
    chat, _, out, reader = tool_chat(
        tmp_path,
        [
            tool_round("edit_file", path="a.txt", old_string="x", new_string="y"),
            answer_round("Ладно"),
        ],
        lines=["объясни", "нет"],
    )
    (tmp_path / "sandbox" / "a.txt").write_text("x", encoding="utf-8")

    # Act
    run(chat.handle("правь"))

    # Assert: два вопроса подряд, файл не тронут
    assert asked(reader) == 2
    assert "a.txt" in out.getvalue()
    assert (tmp_path / "sandbox" / "a.txt").read_text(encoding="utf-8") == "x"


def test_unrecognized_word_means_no(tmp_path: Any) -> None:
    # Arrange: §7 — конечные ответы «да»/«нет»/«объясни»; всё остальное = отказ
    chat, _, _, reader = tool_chat(
        tmp_path,
        [tool_round("write_file", path="a.txt", content="x"), answer_round("понял")],
        lines=["как-то так"],
    )

    # Act
    run(chat.handle("запиши"))

    # Assert
    assert asked(reader) == 1
    assert not (tmp_path / "sandbox" / "a.txt").exists()


def test_approve_never_from_config_skips_the_question(tmp_path: Any) -> None:
    # Arrange: `agent.approve = "never"` (ТЗ §5) — спрашиваем только run_shell
    chat, _, _, reader = tool_chat(
        tmp_path,
        [tool_round("write_file", path="a.txt", content="x"), answer_round("ок")],
        lines=[],
        approve="never",
    )

    # Act
    run(chat.handle("запиши"))

    # Assert
    assert asked(reader) == 0
    assert (tmp_path / "sandbox" / "a.txt").exists()


def test_run_shell_still_asks_when_approve_is_never(tmp_path: Any) -> None:
    # Arrange: §7 и §16 — «never» не отменяет подтверждение команды
    chat, _, out, reader = tool_chat(
        tmp_path,
        [tool_round("run_shell", command="dir"), answer_round("не надо")],
        lines=["нет"],
        approve="never",
    )

    # Act
    run(chat.handle("выполни dir"))

    # Assert: вопрос был, команда не выполнена
    assert asked(reader) == 1
    assert "dir" in out.getvalue()
    assert "не надо" in out.getvalue()


def test_allow_removes_the_question_for_that_tool(tmp_path: Any) -> None:
    # Arrange
    chat, _, out, reader = tool_chat(
        tmp_path,
        [tool_round("write_file", path="a.txt", content="x"), answer_round("готово")],
        lines=["/allow write_file", "да"],
    )

    # Act
    run(chat.handle("/allow write_file"))
    run(chat.handle("запиши a"))

    # Assert: разрешение выдано, вопросов не было
    assert "write_file" in out.getvalue()
    assert asked(reader) == 0
    assert (tmp_path / "sandbox" / "a.txt").exists()


def test_deny_brings_the_question_back(tmp_path: Any) -> None:
    # Arrange
    chat, _, out, reader = tool_chat(
        tmp_path,
        [tool_round("write_file", path="a.txt", content="x"), answer_round("готово")],
        lines=["нет"],
    )
    runtime = chat.agent.runtime
    assert runtime is not None
    assert runtime.allow("write_file")

    # Act
    run(chat.handle("/deny write_file"))
    run(chat.handle("запиши a"))

    # Assert
    assert asked(reader) == 1
    assert "write_file" in out.getvalue()


def test_run_shell_cannot_be_allowed(tmp_path: Any) -> None:
    # Arrange: §7 — команда подтверждается всегда, `/allow` её не выключает
    chat, _, out, _ = tool_chat(tmp_path, [], lines=[])
    runtime = chat.agent.runtime
    assert runtime is not None

    # Act
    run(chat.handle("/allow run_shell"))

    # Assert
    assert runtime.allow("run_shell") is False
    assert "run_shell" not in runtime.allowed
    assert "run_shell" in out.getvalue()


def test_unknown_tool_name_is_an_error_not_a_crash(tmp_path: Any) -> None:
    # Arrange
    chat, _, out, _ = tool_chat(tmp_path, [], lines=[])

    # Act
    run(chat.handle("/allow teleport"))

    # Assert
    assert "teleport" in out.getvalue()


def test_tools_lists_the_seven_names(tmp_path: Any) -> None:
    # Arrange
    chat, _, out, _ = tool_chat(tmp_path, [], lines=[])

    # Act
    run(chat.handle("/tools"))

    # Assert: список и состояние каждого (§7)
    listing = out.getvalue()
    for name in TOOL_NAMES:
        assert name in listing


def test_tools_off_returns_the_loop_to_plain_chat(tmp_path: Any) -> None:
    # Arrange: после `/tools off` вызов инструмента = честная ошибка (§6.1)
    chat, provider, out, _ = tool_chat(
        tmp_path,
        [tool_round("list_dir", path="."), answer_round("не могу")],
        lines=[],
    )

    # Act
    run(chat.handle("/tools off"))
    run(chat.handle("посмотри"))

    # Assert: второй круг не начинался, модель объяснила отказ
    assert chat.runtime is None
    assert len(provider.requests) == 1
    assert translator(RU).t("agent.tools_unsupported") in out.getvalue()


def test_impossible_edit_is_refused_before_asking(tmp_path: Any) -> None:
    # Arrange: diff строится по файлу; если его нет — спрашивать бессмысленно (§7)
    chat, _, out, reader = tool_chat(
        tmp_path,
        [
            tool_round("edit_file", path="нет.txt", old_string="x", new_string="y"),
            answer_round("Ладно"),
        ],
        lines=[],
    )

    # Act
    run(chat.handle("правь"))

    # Assert: вопросов не было, модель получила ошибку валидации
    assert asked(reader) == 0
    assert "Ладно" in out.getvalue()


def test_status_shows_the_tool_state(tmp_path: Any) -> None:
    # Arrange
    chat, _, out, _ = tool_chat(tmp_path, [], lines=[])

    # Act
    run(chat.handle("/status"))

    # Assert
    assert translator(RU).t("chat.status_tools", state=chat.tool_state_line()) in out.getvalue()


def test_tool_result_is_speech_only_not_printed(tmp_path: Any) -> None:
    # Arrange: §11 — stdout только для реплики и статуса; инструмент — в речь
    chat, _, out, _ = tool_chat(
        tmp_path,
        [tool_round("list_dir", path="."), answer_round("Готово")],
        lines=[],
    )

    # Act
    run(chat.handle("посмотри"))

    # Assert: в выводе нет строки результата, но есть реплика модели
    assert "sandbox" not in out.getvalue()
    assert "Готово" in out.getvalue()


def test_sandbox_refusal_is_answered_by_the_model(tmp_path: Any) -> None:
    """Отказ песочницы — это результат, а не конец хода: модель обязана ответить (§7).

    Раньше «все результаты validation» считались бессмысленным кругом: цикл выходил
    без `done`, печатающий поток ждал его вечно, и терминал замирал — ни ввода, ни
    `Esc` (§11 считает это нарушением инварианта, а не мелким багом).
    """
    # Arrange
    chat, provider, out, _ = tool_chat(
        tmp_path,
        [
            tool_round("read_file", path="../secret.txt"),
            answer_round("Файл вне песочницы, читать не стал."),
        ],
        lines=["прочитай ../secret.txt"],
    )

    # Act
    run(chat.handle("прочитай ../secret.txt"))

    # Assert: второй круг отправлен, ответ напечатан, управление вернулось
    assert len(provider.requests) == 2
    assert tool_names_of(provider.requests[1]) == ["read_file"]
    assert "Файл вне песочницы" in out.getvalue()


def test_unknown_tool_does_not_loop_and_closes_the_stream(tmp_path: Any) -> None:
    """Инструмента нет — второй круг ничего не изменит, но `done` обязателен (§3)."""
    # Arrange
    chat, provider, _, _ = tool_chat(
        tmp_path, [tool_round("teleport", where="домой")], lines=["позови teleport"]
    )

    # Act
    run(chat.handle("позови неизвестный инструмент"))

    # Assert: ровно один запрос (второй круг ничего бы не изменил) и закрытый стрим
    assert len(provider.requests) == 1
    reasons = [
        str(event.payload.get("finish_reason", ""))
        for event in chat.agent.bus.history()
        if event.type == "done"
    ]
    assert reasons == ["tool_calls", "error"]


def test_turn_survives_a_stream_without_finish(tmp_path: Any) -> None:
    """Если `done` всё-таки не пришёл, печать закрывается сама (§11, `_drain`)."""
    # Arrange: лента без Finish — стрим обрывается на середине
    chat, _, out, _ = tool_chat(tmp_path, [[Delta(text="Недописанная реплика.")]], lines=["привет"])

    # Act
    run(chat.handle("привет"))

    # Assert
    assert "Недописанная реплика." in out.getvalue()
