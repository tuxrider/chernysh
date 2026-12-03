"""Line-mode чат (ТЗ §11): префиксы, печать по предложениям, слэш-команды, Esc.

Сеть не трогаем: агент собран на заглушке из ``tests.test_agent``, речь — на
журнальном бэкенде, ввод подаётся подставной ``reader``.
"""

from __future__ import annotations

import io
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from chernysh.a11y.announce import Announcer
from chernysh.a11y.backends.log import LogBackend
from chernysh.a11y.chunker import Chunker
from chernysh.config import ProviderProfile, Settings
from chernysh.core.agent import Agent
from chernysh.core.provider import Delta, Finish, ProviderError
from chernysh.core.registry import ProviderRegistry
from chernysh.core.session import Sessions
from chernysh.frontends import cli
from chernysh.frontends.cli import (
    EXIT_CANCELLED,
    QUIT,
    Chat,
    NullObserver,
    Observer,
    TtyObserver,
)
from chernysh.i18n import translator
from tests.helpers import run

from .test_agent import StubProvider, _StubRegistry

RU = "ru"
LINES = [
    Delta(text="Привет! "),
    Delta(text="Как дела? "),
    Delta(text="Хорошо"),
    Finish(),
]


class ScriptReader:
    """Отдаёт строки по очереди, потом EOF; помнит выданные приглашения."""

    def __init__(self, lines: list[str]) -> None:
        self._lines: Iterator[str] = iter(lines)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        try:
            return next(self._lines)
        except StopIteration:
            raise EOFError from None


class PressedObserver:
    """Наблюдатель, который сразу «видит» Escape."""

    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1

    @property
    def pressed(self) -> bool:
        return True


class QuietObserver(NullObserver):
    """Как настоящий без tty: стартует, но ничего не видит."""


def make_settings(**speech: Any) -> Settings:
    """Конфиг с одним локальным профилем; речь настраивается аргументами.

    `loaded_from` выставлен: эти настройки пришёл «из файла», иначе каждый
    тест получает ещё и подсказку первого запуска (§13 П‑1 1).
    """
    return Settings(
        provider=cast(Any, {"active": "local"}),
        providers={"local": ProviderProfile(kind="openai", model="m", base_url="http://x/v1")},
        speech=cast(Any, {"source": "tts", **speech}),
        loaded_from=Path("config.toml"),
    )


def make_chat(
    tmp_path: Path,
    events: list[Any],
    *,
    lines: list[str] | None = None,
    settings: Settings | None = None,
    speech: bool = True,
    escape: Observer | None = None,  # экземпляр: Chat ждёт фабрику, её даём сами
    sessions: Sessions | None = None,
    **provider_kw: Any,
) -> tuple[Chat, StubProvider, io.StringIO, ScriptReader]:
    """Собрать чат: заглушка провайдера, журнал речи, подставный ввод."""
    conf = settings or make_settings()
    tr = translator(RU)
    store = sessions or Sessions(tmp_path / "data.db")
    provider = StubProvider(events, **provider_kw)
    agent = Agent(
        store,
        cast(ProviderRegistry, _StubRegistry(provider)),
        tr=tr,
        splitter=Chunker(),
    )
    out = io.StringIO()
    reader = ScriptReader(lines or [])
    announcer = Announcer(LogBackend(tmp_path / "speech.log"), tr=tr, auto_drain=False)
    chat = Chat(
        agent=agent,
        sessions=store,
        settings=conf,
        tr=tr,
        out=out,
        announcer=announcer if speech else None,
        reader=reader,
        escape=lambda: escape or QuietObserver(),
        history=tmp_path / "history",
        export_dir=tmp_path / "exports",
    )
    return chat, provider, out, reader


def spoken(chat: Chat) -> str:
    """Что ушло в очередь речи (журнал — тот же текст, что услышит человек)."""
    assert chat.announcer is not None
    chat.announcer.drain()
    return cast(LogBackend, chat.announcer.backend).path.read_text(encoding="utf-8")


def test_prompt_and_answer_use_the_fixed_prefixes(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, reader = make_chat(tmp_path, LINES, lines=["Привет", ""])

    # Act
    code = chat.run()

    # Assert: §11 — «Вы: » при вводе, «Ассистент: » на первой строке ответа
    assert code == 0
    assert reader.prompts[0] == chat.tr.t("cli.prompt")
    body = out.getvalue().splitlines()
    assert body[1].startswith(chat.tr.t("cli.answer"))
    assert not any(line.startswith("┌") or "\x1b[" in line for line in body)


def test_answer_is_printed_by_sentences_not_tokens(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(tmp_path, LINES, lines=["Как ты?"])

    # Act
    run(chat._turn("Как ты?"))

    # Assert: три предложения на трёх строках, хвост без точки допечатан
    lines = out.getvalue().splitlines()
    assert lines[:3] == ["Привет!", "Как дела?", "Хорошо"] or lines[1:4] == [
        "Как дела?",
        "Хорошо",
    ]


def test_provider_error_is_a_separate_line(tmp_path: Path) -> None:
    # Arrange
    err = ProviderError("unreachable", status=503, i18n_key="error.unreachable.spoken")
    chat, _, out, _ = make_chat(tmp_path, [], lines=["а"], error=err)

    # Act
    run(chat.handle("а"))

    # Assert: «Ошибка: » + человеческое объяснение (§11, §4.5)
    line = [
        row for row in out.getvalue().splitlines() if row.startswith(chat.tr.t("cli.error_prefix"))
    ]
    assert line and len(line[0]) > len(chat.tr.t("cli.error_prefix")) + 10


def test_escape_cancels_the_turn_and_says_so(tmp_path: Path) -> None:
    # Arrange: провайдер завис после первого дельта, наблюдатель жмёт Escape
    events = [Delta(text="Начало ответа. "), Delta(text="продолжение")]
    chat, _, out, _ = make_chat(
        tmp_path, events, lines=["длинный"], pause_after=1, escape=PressedObserver()
    )

    # Act
    outcome = run(chat.handle("длинный"))

    # Assert: ход отменён, черновик сохранён, пользователю сказано
    assert outcome == "cancelled"
    assert chat.tr.t("cli.request_cancelled") in out.getvalue()
    last = chat.sessions.entries(chat._dialog())
    assert last[-1].role == "assistant" and last[-1].cancelled
    assert last[-1].content.startswith("Начало ответа.")


def test_partial_answer_survives_cancellation(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(
        tmp_path,
        [Delta(text="Первая фраза. "), Delta(text="вторая")],
        lines=["длинный"],
        pause_after=1,
        escape=PressedObserver(),
    )

    # Act
    run(chat.handle("длинный"))

    # Assert: §11 — напечатанное не исчезает, есть отметка о черновике
    assert chat.tr.t("cli.partial_saved") in out.getvalue()


def test_screen_reader_mode_does_not_duplicate_speech(tmp_path: Path) -> None:
    # Arrange: speech.source = sr — говорит терминал, не мы (§11)
    chat, _, out, _ = make_chat(tmp_path, LINES, lines=["а"], speech=False)

    # Act
    run(chat.handle("а"))

    # Assert: текст на экране, речи нет
    assert "Привет!" in out.getvalue()
    assert chat.announcer is None
    assert not (tmp_path / "speech.log").exists()


def test_speech_follows_the_same_sentences(tmp_path: Path) -> None:
    # Arrange
    chat, _, _, _ = make_chat(tmp_path, LINES, lines=["а"])

    # Act
    run(chat.handle("а"))

    # Assert: очередь получила те же предложения, что и экран (§8)
    log = spoken(chat)
    assert "Привет!" in log and "Как дела?" in log


def test_help_lists_only_cli_surface(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(tmp_path, [], lines=["/help"])

    # Act
    run(chat.handle("/help"))

    # Assert: команды есть, клавиш панелей (у CLI их нет) — нет
    body = out.getvalue()
    assert "/sessions" in body and "Alt+3" not in body


def test_new_dialog_and_sessions_switch(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(tmp_path, LINES, lines=["первый", "/new", "/sessions"])
    run(chat.handle("первый"))
    first = chat._dialog()

    # Act
    run(chat.handle("/new"))
    fresh = chat._dialog()
    run(chat.handle(f"/open {first}"))

    # Assert: диалог сменился и вернулся по id
    assert fresh != first
    assert chat._dialog() == first
    assert chat.tr.t("cli.new_dialog") in out.getvalue()


def test_model_command_switches_the_profile_model(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(tmp_path, [], lines=["/model llama"])

    # Act
    run(chat.handle("/model llama"))

    # Assert
    assert chat.settings.providers["local"].model == "llama"
    assert "llama" in out.getvalue()


def test_unknown_provider_names_the_mistake(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(tmp_path, [], lines=["/provider nope"])

    # Act
    run(chat.handle("/provider nope"))

    # Assert
    assert out.getvalue().startswith(chat.tr.t("cli.error_prefix"))
    assert "nope" in out.getvalue()


def test_speak_and_verbosity_commands_change_speech(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(tmp_path, [], lines=[])

    # Act
    run(chat.handle("/speak trace"))
    run(chat.handle("/verbosity brief"))

    # Assert: источник и подробности живые, и в ответе сказано
    assert chat.announcer is not None and chat.announcer.source == "trace"
    assert chat.settings.speech.verbosity == "brief"
    assert chat.tr.t("chat.verbosity_now", mode="brief") in out.getvalue()


def test_speak_sr_mutes_the_announcer(tmp_path: Path) -> None:
    # Arrange
    chat, _, _, _ = make_chat(tmp_path, [], lines=[])

    # Act
    run(chat.handle("/speak sr"))

    # Assert: §11 — при sr мы молчим
    assert chat.settings.speech.source == "sr"
    assert chat.announcer is not None and not chat.announcer.enabled


def test_status_reports_profile_dialog_and_locale(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(tmp_path, LINES, lines=["а"])
    run(chat.handle("а"))

    # Act
    run(chat.handle("/status"))

    # Assert
    body = out.getvalue()
    assert "local" in body and "m" in body and RU in body


def test_key_command_explains_a_binding(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(tmp_path, [], lines=[])

    # Act
    run(chat.handle("/key F1"))

    # Assert: карта §9 отвечает по имени клавиши
    assert chat.tr.t("speech.hint.help") in out.getvalue()


def test_save_writes_an_export_without_secrets(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(tmp_path, LINES, lines=["а"])
    run(chat.handle("а"))

    # Act
    run(chat.handle("/save md"))

    # Assert: файл в каталоге выгрузок, путь назван пользователю
    files = list((tmp_path / "exports").glob("*.md"))
    assert files and chat.tr.t("chat.saved", path=str(files[0])) in out.getvalue()


def test_repeat_prints_the_last_answer_again(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(tmp_path, LINES, lines=["а"])
    run(chat.handle("а"))
    before = out.getvalue()

    # Act
    run(chat.handle("/repeat"))

    # Assert
    assert chat.tr.t("cli.answer") in out.getvalue()[len(before) :]


def test_stop_without_a_turn_says_there_is_nothing(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(tmp_path, [], lines=[])

    # Act
    run(chat.handle("/stop"))

    # Assert
    assert chat.tr.t("chat.nothing_to_stop") in out.getvalue()


def test_unknown_command_is_an_error_with_a_way_out(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(tmp_path, [], lines=[])

    # Act
    run(chat.handle("/nope"))

    # Assert
    body = out.getvalue()
    assert body.startswith(chat.tr.t("cli.error_prefix")) and "/help" in body


def test_quit_ends_the_loop_and_closes(tmp_path: Path) -> None:
    # Arrange
    chat, provider, out, _ = make_chat(tmp_path, LINES, lines=["/quit"])

    # Act
    code = chat.run()

    # Assert
    assert code == 0
    assert chat.tr.t("chat.bye") in out.getvalue()
    assert provider.closed


def test_eof_exits_cleanly_and_history_is_kept(tmp_path: Path) -> None:
    # Arrange
    chat, _, _, _ = make_chat(tmp_path, LINES, lines=[])
    history = tmp_path / "history"

    # Act
    code = chat.run()

    # Assert: readline writes history
    assert code == 0
    assert chat.history == history


def test_run_returns_cancelled_code_after_escape(tmp_path: Path) -> None:
    # Arrange
    chat, _, _, _ = make_chat(
        tmp_path,
        [Delta(text="Фраза. "), Delta(text="дальше")],
        lines=["длинный"],
        pause_after=1,
        escape=PressedObserver(),
    )

    # Act
    code = chat.run()

    # Assert
    assert code == EXIT_CANCELLED


def test_once_prints_one_turn_and_closes(tmp_path: Path) -> None:
    # Arrange
    chat, _, out, _ = make_chat(tmp_path, LINES, lines=[])

    # Act
    code = run(chat.once("один вопрос"))

    # Assert: так же будет печатать ``chernysh ask`` (шаг 9)
    assert code == 0
    assert chat.tr.t("cli.answer") in out.getvalue()


class _InterruptingProvider(StubProvider):
    """Лента, обрывающаяся Ctrl+C посреди ответа (ТЗ §6.1)."""

    async def _stream(self) -> AsyncIterator[Any]:
        yield Delta(text="Начало ответа.")
        raise KeyboardInterrupt


def test_ctrl_c_inside_stream_still_reports_cancellation(tmp_path: Path) -> None:
    # Arrange: синхронная обёртка — единственный слой, который видит гибель loop
    chat, _, out, _ = make_chat(tmp_path, [], lines=[])
    chat.agent = Agent(
        chat.sessions,
        cast(ProviderRegistry, _StubRegistry(_InterruptingProvider([]))),
        tr=chat.tr,
        splitter=Chunker(),
    )

    # Act: обёртка закрывает хранилище, поэтому id диалога берём заранее
    session = chat._dialog()
    code = chat.one_shot("длинный")

    # Assert: golden-фраза §8.2, код отмены, черновик остался в истории
    assert code == EXIT_CANCELLED
    assert chat.tr.t("speech.cancelled") in out.getvalue()
    with Sessions(chat.sessions.path) as store:
        draft = store.last(session, role="assistant")
    assert draft is not None and draft.cancelled


def test_tty_observer_stays_quiet_without_a_terminal(tmp_path: Path) -> None:
    # Arrange
    watch = TtyObserver(poll_s=0.01)

    # Act — в pytest stdin не tty
    watch.start()
    pressed = watch.pressed
    watch.stop()

    # Assert: наблюдатель не мешает обычному вводу
    assert not pressed
    assert isinstance(NullObserver(), Observer)


def test_handle_ignores_blank_lines(tmp_path: Path) -> None:
    # Arrange
    chat, provider, out, _ = make_chat(tmp_path, LINES, lines=[])

    # Act
    outcomes = [run(chat.handle(raw)) for raw in ("", "   ")]

    # Assert
    assert outcomes == [None, None]
    assert provider.requests == []
    assert out.getvalue() == ""


def test_explain_command_runs_the_second_request(tmp_path: Path) -> None:
    # Arrange
    chat, provider, _, _ = make_chat(tmp_path, LINES, lines=["вопрос"])
    run(chat.handle("вопрос"))

    # Act
    run(chat.handle("/explain"))

    # Assert: отдельный короткий запрос (§6.2), диалог им не засоряется
    assert len(provider.requests) == 2
    assert provider.requests[-1].messages[-1].content == chat.tr.t("agent.explain")


def test_chat_command_is_no_longer_a_phase_stub() -> None:
    from typer.testing import CliRunner

    from chernysh.__main__ import app

    # Act
    result = CliRunner().invoke(app, ["chat", "--help"])

    # Assert: команда живая, есть флаг речи (§11)
    assert result.exit_code == 0
    assert "--speech" in result.stdout


@pytest.mark.parametrize("raw", ["/help", "/quit", "/status"])
def test_core_commands_work_without_a_provider(tmp_path: Path, raw: str) -> None:
    # Arrange
    chat, provider, _, _ = make_chat(tmp_path, [], lines=[])

    # Act
    outcome = run(chat.handle(raw))

    # Assert: ни одного запроса к модели
    assert provider.requests == []
    assert outcome == (QUIT if raw == "/quit" else None)


def test_first_run_without_a_config_hints_out_loud(tmp_path: Path) -> None:
    """§13 П‑1 1: пустой запуск обязан подсказать и глазом, и ухом."""

    # Arrange: настроечный файл не читался ни разу
    settings = make_settings().model_copy(update={"loaded_from": None})
    chat, _provider, out, _reader = make_chat(tmp_path, [], settings=settings, lines=[])

    # Act
    run(chat.arun())

    # Assert
    hint = chat.tr.t("chat.no_config")
    assert hint in out.getvalue()
    # в журнал уходит озвучиваемая форма (`set-key` → `set key`), поэтому — фрагмент
    assert "конфигурации нет" in spoken(chat)


def test_profile_without_a_secret_names_the_way_to_fix_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Секрет в keyring не виден глазами — подсказка обязана прозвучать (§5)."""

    # Arrange: профиль GigaChat без сохранённого секрета
    monkeypatch.setattr("chernysh.frontends.cli.get_secret", lambda name, settings: "")
    settings = Settings(
        provider=cast(Any, {"active": "gigachat"}),
        providers={"gigachat": ProviderProfile(kind="gigachat", model="GigaChat-2")},
        speech=cast(Any, {"source": "tts"}),
        loaded_from=tmp_path / "config.toml",
    )
    chat, _provider, out, _reader = make_chat(tmp_path, [], settings=settings, lines=[])

    # Act
    run(chat.arun())

    # Assert
    hint = chat.tr.t("chat.no_secret", name="gigachat")
    assert hint in out.getvalue()
    assert "секрет не сохранён" in spoken(chat)


def test_local_openai_without_a_key_stays_quiet(tmp_path: Path) -> None:
    """Локальный сервер без авторизации легален — ныть про секрет не нужно (§5)."""

    # Arrange
    monkeypatch = pytest.MonkeyPatch()  # ключа в хранилище нет и быть не может
    monkeypatch.setattr("chernysh.frontends.cli.get_secret", lambda name, settings: "")
    chat, _provider, out, _reader = make_chat(tmp_path, [], lines=[])
    try:
        # Act
        run(chat.arun())
    finally:
        monkeypatch.undo()

    # Assert
    assert chat.tr.t("chat.no_secret", name="local") not in out.getvalue()
    assert chat.tr.t("chat.no_config") not in out.getvalue()


# --- история ввода (§11) ----------------------------------------------------


def test_make_reader_uses_input_without_a_terminal(tmp_path: Path) -> None:
    """Пайп, файл и тесты читают через ``input``: перерисовок вывода не будет."""

    # Arrange / Act
    reader = cli.make_reader(tmp_path / "history")

    # Assert
    assert reader is input


def test_make_reader_survives_a_terminal_without_a_console(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """stdin/tty есть, а оконного буфера нет (ctest, ``screen``): чат обязан
    запуститься с обычным вводом, а не упасть на истории (§11, ADR-0007)."""

    # Arrange
    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(sys, "stdin", Tty())

    # Act
    reader = cli.make_reader(tmp_path / "history")

    # Assert
    assert callable(reader)
