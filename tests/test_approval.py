"""Подтверждения (ТЗ §7): ввод, «объясни», таймаут, политика и события.

Рантайм проверяется на фейковом инструменте: важно не то, что делает disk, а
то, в каком порядке идут события §3, что попадает в историю для модели и что
происходит при каждом из трёх ответов пользователя.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from chernysh.core.events import EventBus
from chernysh.core.provider import ToolCall
from chernysh.core.tools import Tool, ToolContext, ToolSpec
from chernysh.core.tools.base import ApprovalDraft
from chernysh.core.tools.runtime import ToolRuntime
from chernysh.i18n import Translator
from tests.helpers import run


def make_tool(
    name: str = "write_file",
    *,
    confirm: str = "always",
    log: list[str] | None = None,
    output: str = "готово",
    preview: bool = True,
) -> Tool:
    """Инструмент-заглушка: пишет в `log`, если его всё-таки позвали."""
    seen = log if log is not None else []

    def handler(args: dict[str, Any], ctx: ToolContext) -> str:
        seen.append(name)
        return output

    def draft(args: dict[str, Any], ctx: ToolContext) -> ApprovalDraft:
        return ApprovalDraft(
            kind="write",
            title=ctx.tr.t("tool.title.file", path="src/app.py"),
            detail="добавлено 3 строки, удалено 1",
            lines=("+новая", "-старая"),
            remember=str(args.get("remember", "")),
        )

    return Tool(
        spec=ToolSpec(name=name, description=name, parameters={}, confirm=confirm),  # type: ignore[arg-type]
        handler=handler,
        preview=draft if preview else None,
    )


def runtime(
    tools: Sequence[Tool],
    *,
    answer: Any = "да",
    bus: EventBus | None = None,
    tr: Translator,
    tmp_path: Path,
    **options: Any,
) -> ToolRuntime:
    ctx = ToolContext(sandbox=tmp_path, tr=tr)
    approver = options.pop("approver", None) or (lambda request: answer)
    return ToolRuntime(tools, ctx, bus=bus or EventBus(), approver=approver, **options)


def payloads(bus: EventBus, type_: str) -> list[dict[str, Any]]:
    return [event.payload for event in bus.history() if event.type == type_]


def test_order_of_events_matches_the_spec(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    bus = EventBus()
    done: list[str] = []
    rt = runtime([make_tool(log=done)], bus=bus, tr=tr, tmp_path=tmp_path)

    # Act
    run(rt.execute([ToolCall(id="c1", name="write_file", arguments={"path": "src/app.py"})]))

    # Assert: сначала «модель попросила», потом спросили, потом ответ и итог (§6.1)
    assert bus.types() == ["tool_call", "approval_request", "approval_result", "tool_result"]
    assert done == ["write_file"]


@pytest.mark.parametrize("answer", ["да", "д", "y", "yes", "1", " ДА "])
def test_any_yes_word_runs_the_tool(answer: str, tr: Translator, tmp_path: Path) -> None:
    # Arrange
    done: list[str] = []
    bus = EventBus()
    rt = runtime([make_tool(log=done)], answer=answer, bus=bus, tr=tr, tmp_path=tmp_path)

    # Act
    outcome = run(rt.execute([ToolCall(id="c1", name="write_file", arguments={})]))[0]

    # Assert
    assert done == ["write_file"]
    assert outcome.result.ok and outcome.decision == "yes"
    assert payloads(bus, "approval_result")[0]["decision"] == "yes"


@pytest.mark.parametrize(
    "answer",
    ["нет", "н", "n", "no", "esc", "escape", "0", "", None, "чушь"],
)
def test_refusal_and_garbage_never_run_the_tool(
    answer: Any, tr: Translator, tmp_path: Path
) -> None:
    # Arrange
    done: list[str] = []
    bus = EventBus()
    rt = runtime([make_tool(log=done)], answer=answer, bus=bus, tr=tr, tmp_path=tmp_path)

    # Act
    outcome = run(rt.execute([ToolCall(id="c1", name="write_file", arguments={})]))[0]

    # Assert: отказ — это исход, он в истории и в событии (§3, §6.3)
    assert done == []
    assert not outcome.result.ok and outcome.result.code == "denied"
    assert outcome.result.summary == "Отклонено: write_file"
    assert outcome.message is not None
    assert "отказал" in (outcome.message.content or "")
    assert payloads(bus, "approval_result")[0]["decision"] == "no"


def test_request_payload_carries_the_golden_text(tr: Translator, tmp_path: Path) -> None:
    # Act
    bus = EventBus()
    rt = runtime([make_tool()], bus=bus, tr=tr, tmp_path=tmp_path)
    run(rt.execute([ToolCall(id="c1", name="write_file", arguments={})]))

    # Assert: §3 требует id/kind/title/detail/options
    request = payloads(bus, "approval_request")[0]
    assert request["id"] == "ap1" and request["kind"] == "write"
    assert request["title"] == "Изменить файл src/app.py"
    assert request["detail"] == "добавлено 3 строки, удалено 1"
    assert request["options"] == ["да", "нет", "объясни"]


def test_explain_shows_the_diff_and_asks_again(tr: Translator, tmp_path: Path) -> None:
    # Arrange: «объясни», потом «да»
    asked: list[Any] = []

    def approver(request: Any) -> str:
        asked.append(request)
        return "объясни" if len(asked) == 1 else "да"

    bus = EventBus()
    rt = runtime([make_tool()], approver=approver, bus=bus, tr=tr, tmp_path=tmp_path)

    # Act
    outcome = run(rt.execute([ToolCall(id="c1", name="write_file", arguments={})]))[0]

    # Assert: второй вопрос несёт строки diff и заголовок с пометкой (§7)
    assert len(asked) == 2
    assert asked[1].lines == ("+новая", "-старая")
    assert asked[1].title == "Изменить файл src/app.py: подробности построчно"
    assert outcome.result.ok
    assert [p["decision"] for p in payloads(bus, "approval_result")] == ["explain", "yes"]


def test_explain_is_not_an_infinite_loop(tr: Translator, tmp_path: Path) -> None:
    # Arrange: пользователь просит «объясни» без конца
    done: list[str] = []
    rt = runtime(
        [make_tool(log=done)], answer="объясни", tr=tr, tmp_path=tmp_path, approval_timeout_s=5
    )

    # Act
    outcome = run(rt.execute([ToolCall(id="c1", name="write_file", arguments={})]))[0]

    # Assert: после трёх попыток — отказ, инструмент не вызван (§7: диалог не виснет)
    assert done == [] and not outcome.result.ok


def test_timeout_denies_and_says_why(tr: Translator, tmp_path: Path) -> None:
    # Arrange: спрашивающий медлит дольше лимита
    def slow(request: Any) -> str:
        time.sleep(0.2)
        return "да"

    bus = EventBus()
    rt = runtime([make_tool()], approver=slow, bus=bus, tr=tr, tmp_path=tmp_path)
    rt.approval_timeout_s = 0.01

    # Act
    outcome = run(rt.execute([ToolCall(id="c1", name="write_file", arguments={})]))[0]

    # Assert: §7 — «Подтверждение не получено, действие отменено»
    assert not outcome.result.ok and outcome.result.code == "denied"
    timeout = [p for p in payloads(bus, "approval_result") if p.get("reason") == "timeout"]
    assert timeout[0]["spoken"] == "Подтверждение не получено, действие отменено"


def test_without_an_approver_nothing_dangerous_happens(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    done: list[str] = []
    ctx = ToolContext(sandbox=tmp_path, tr=tr)
    rt = ToolRuntime([make_tool(log=done)], ctx, bus=EventBus())

    # Act
    outcome = run(rt.execute([ToolCall(id="c1", name="write_file", arguments={})]))[0]

    # Assert: нет спрашивающего — нет действия (§7)
    assert done == [] and outcome.result.code == "denied"


def test_run_shell_is_confirmed_even_with_approve_never(tr: Translator, tmp_path: Path) -> None:
    # Arrange: §16 делает это пунктом приёмки Ф2
    asked: list[Any] = []
    ctx = ToolContext(sandbox=tmp_path, tr=tr)
    rt = ToolRuntime(
        [make_tool("run_shell", preview=False)],
        ctx,
        bus=EventBus(),
        approver=lambda request: asked.append(request) or "нет",
        approve_mode="never",
    )

    # Act
    outcome = run(rt.execute([ToolCall(id="c1", name="run_shell", arguments={})]))[0]

    # Assert
    assert len(asked) == 1 and not outcome.result.ok


def test_read_only_tools_do_not_ask(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    bus = EventBus()
    rt = runtime([make_tool("read_file", confirm="never")], bus=bus, tr=tr, tmp_path=tmp_path)

    # Act
    run(rt.execute([ToolCall(id="c1", name="read_file", arguments={})]))

    # Assert
    assert "approval_request" not in bus.types()


def test_new_domain_policy_remembers_the_answer(tr: Translator, tmp_path: Path) -> None:
    # Arrange: веб-инструмент спрашивает один раз на домен (§7)
    asked: list[Any] = []

    def approver(request: Any) -> str:
        asked.append(request)
        return "да"

    def draft(args: dict[str, Any], ctx: ToolContext) -> ApprovalDraft:
        return ApprovalDraft(kind="web", title="Открыть страницу", remember="example.com")

    tool = Tool(
        spec=ToolSpec(name="web_fetch", confirm="new_domain", parameters={}),
        handler=lambda args, ctx: "текст страницы",
        preview=draft,
    )
    ctx = ToolContext(sandbox=tmp_path, tr=tr)
    rt = ToolRuntime([tool], ctx, bus=EventBus(), approver=approver)

    # Act
    run(rt.execute([ToolCall(id="c1", name="web_fetch", arguments={"url": "https://example.com"})]))
    run(rt.execute([ToolCall(id="c2", name="web_fetch", arguments={"url": "https://example.com"})]))
    run(rt.execute([ToolCall(id="c3", name="web_fetch", arguments={"url": "https://other.test"})]))

    # Assert: на второй запрос к тому же домену не спрашиваем, на новый домен — спрашиваем
    assert [request.kind for request in asked] == ["web", "web"]
    assert rt.domains == {"example.com"}


def test_unknown_tool_is_a_spoken_validation_error(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    bus = EventBus()
    rt = runtime([make_tool("read_file", confirm="never")], bus=bus, tr=tr, tmp_path=tmp_path)

    # Act
    outcome = run(rt.execute([ToolCall(id="c1", name="no_such", arguments={})]))[0]

    # Assert: цикл жив, модель получает объяснение (§17.1)
    assert outcome.result.code == "validation"
    assert outcome.result.detail == "Неизвестный инструмент no_such"
    assert payloads(bus, "tool_result")[0]["code"] == "validation"


def test_secrets_in_tool_output_never_reach_history_or_speech(
    tr: Translator, tmp_path: Path
) -> None:
    # Arrange
    rt = runtime(
        [make_tool("read_file", confirm="never", output="token: abcdef123456, ключ sk-abcdefgh12")],
        tr=tr,
        tmp_path=tmp_path,
    )

    # Act
    outcome = run(rt.execute([ToolCall(id="c1", name="read_file", arguments={})]))[0]

    # Assert: §7 — маскировка до того, как вывод увидел пользователь (§16 Ф2)
    assert "abcdef123456" not in outcome.message.content  # type: ignore[union-attr]
    assert "sk-abcdefgh12" not in outcome.result.output


def test_elapsed_ms_comes_from_the_injected_clock(tr: Translator, tmp_path: Path) -> None:
    # Arrange
    stamps = iter([100.0, 100.25])
    ctx = ToolContext(sandbox=tmp_path, tr=tr, clock=lambda: 0.0)
    rt = ToolRuntime([make_tool("read_file", confirm="never")], ctx, bus=EventBus())
    rt._clock = lambda: next(stamps)  # type: ignore[method-assign]

    # Act
    outcome = run(rt.execute([ToolCall(id="c1", name="read_file", arguments={})]))[0]

    # Assert: §3 просит `elapsed_ms` в `tool_result`
    assert outcome.result.elapsed_ms == 250
    assert payloads(rt.bus, "tool_result")[0]["elapsed_ms"] == 250  # type: ignore[attr-defined]
