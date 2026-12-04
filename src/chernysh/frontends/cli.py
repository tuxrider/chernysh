"""Line-mode клиент ``chernysh chat`` (ТЗ §11, карта клавиш §9).

Правила слоя (§11):

* только append в stdout — без alt-screen, рамок, цвета и перерисовок;
* ответ печатается порциями по предложениям (событие ``sentence``), не по токенам;
* приглашение ``Вы: ``, ответ ``Ассистент: ``, ошибка отдельной строкой с ``Ошибка:``
  и объяснением, что делать дальше;
* речь не дублируется, когда озвучку ведёт скринридер (``speech.source == "sr"``);
* история ввода — ``state_dir()/history``, без секретов.

Бизнес-логики здесь нет (§17.3): ход делает :class:`core.agent.Agent`, фразы знает
``i18n``, карту — :mod:`a11y.keys`.

Известное ограничение line-mode: во время ответа наблюдатель за ``Esc`` читает
клавиатуру сам, поэтому нажатые в этот момент символы в следующее приглашение не
попадают.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import signal
import sys
import threading
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from types import FrameType
from typing import Any, Protocol, TextIO, cast, runtime_checkable

from ..a11y.announce import Announcer, EventSpeaker, pick_backend
from ..a11y.backends.base import BackendUnavailable
from ..a11y.chunker import Chunker
from ..a11y.keys import Action, Command, commands, help_lines, resolve, resolve_cmd
from ..a11y.keys import hint as key_hint
from ..config import (
    Settings,
    data_db_path,
    data_dir,
    get_secret,
    load_settings,
    speech_log_path,
    state_dir,
)
from ..core.agent import Agent
from ..core.capabilities import SettingCache
from ..core.export import ExportFormat, mask_secrets
from ..core.export import filename as export_name
from ..core.export import render as render_export
from ..core.provider import ProviderError
from ..core.registry import ProviderRegistry
from ..core.session import Sessions, in_thread
from ..core.tools import (
    ApprovalRequest,
    Decision,
    ToolContext,
    ToolRuntime,
    clean_env,
    default_tools,
)
from ..i18n import Translator, translator

#: как часто опрашивать наблюдателя за ``Esc`` — заметно для глаза, не греет CPU
ESC_POLL_S = 0.05
#: длина истории readline
HISTORY_LIMIT = 500
#: коды выхода line-mode (130 — как в Ф0 для Ctrl+C)
EXIT_OK = 0
EXIT_FAIL = 1
EXIT_CANCELLED = 130
#: что возвращает :meth:`Chat.handle` при команде выхода
QUIT = "quit"
#: чем печатают историю форматы (§6.3)
FORMATS: tuple[str, ...] = ("md", "txt", "html")


@runtime_checkable
class Reader(Protocol):
    """Источник строк ввода: ``input`` в жизни, подставка в тестах."""

    def __call__(self, prompt: str) -> str: ...


@runtime_checkable
class Observer(Protocol):
    """Наблюдатель за ``Esc``: заводится на время ответа и отвечает на вопрос."""

    def start(self) -> None: ...

    def stop(self) -> None: ...

    @property
    def pressed(self) -> bool: ...


class NullObserver:
    """Наблюдатель «ничего не вижу» — пайп, тесты, отсутствие tty."""

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    @property
    def pressed(self) -> bool:
        return False


class TtyObserver:
    """Ловит ``Esc`` и Ctrl+C, пока идёт ход (ТЗ §9: ``Esc`` — остановить).

    Читает ``stdin`` в cbreak-режиме только пока активен, поэтому обычный ввод
    ``readline`` ему не мешает; при ошибке терминала молча сдаётся. Ctrl+C на
    время хода превращается в тот же флаг: иначе ``KeyboardInterrupt`` выкидывает
    из цикла событий, и черновик ответа теряется вместе с печатью (§6.1).
    """

    def __init__(self, *, poll_s: float = ESC_POLL_S) -> None:
        """Args: poll_s — пауза между опросами клавиатуры."""
        self._poll_s = poll_s
        self._pressed = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._previous: Any = None

    def start(self) -> None:
        """Запустить поток и перехватить Ctrl+C, если stdin — терминал."""
        if self._thread is not None or not _stdin_tty():
            return
        self._pressed = False
        self._stop.clear()
        self._previous = _watch_ctrl_c(self._on_ctrl_c)
        self._thread = threading.Thread(target=self._run, name="chernysh-esc", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Остановить поток и вернуть прежний обработчик Ctrl+C."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self._poll_s * 4)
            self._thread = None
        _release_ctrl_c(self._previous)
        self._previous = None

    @property
    def pressed(self) -> bool:
        """Нажимали ли ``Esc`` или Ctrl+C с момента :meth:`start`."""
        return self._pressed

    def _on_ctrl_c(self, signum: int, frame: FrameType | None) -> None:
        """Обработчик SIGINT: только поставить флаг — отменит ход опросчик."""
        del signum, frame
        self._pressed = True

    def _run(self) -> None:
        while not self._stop.wait(self._poll_s):
            if _escape_key():
                self._pressed = True
                return


def file_history(path: str | Path) -> Any:
    """Файл истории ввода, который не может уронить чат (§11, §17.3).

    Поймано на живой машине (Windows, NVDA): каталог `state/` не создавался, и
    `prompt_toolkit` падал в потоке событий прямо на `Enter` с предложением «Press
    ENTER to continue…». Для скринридера это тупик: строка введена, ответа нет.
    Поэтому каталог создаём заранее, а запись терпит ошибку — стрелка вверх
    пропадает, чат живёт.

    Args:
        path: файл истории (`state_dir()/history`, §11).

    Returns:
        Экземпляр `FileHistory` с подажением ошибок записи.
    """
    from prompt_toolkit.history import FileHistory

    target = Path(path)
    with contextlib.suppress(OSError):  # нет прав на домашний каталог — история не главное
        target.parent.mkdir(parents=True, exist_ok=True)

    class _QuietHistory(FileHistory):
        """Та же история, но отказ записи не выходит в поток событий."""

        def store_string(self, string: str) -> None:
            with contextlib.suppress(OSError):
                super().store_string(string)

    return _QuietHistory(str(target))


def make_reader(history: Path) -> Reader:
    """Чем читать строку ввода: история по §11, а без терминала — обычный ``input``.

    Файл истории — обязателен: стрелка вверх должна вспоминать прошлые строки и
    на Windows, где ``readline`` из stdlib нет. Его ведёт ``prompt_toolkit``
    (ADR-0007); если библиотеки нет, остаётся ``readline`` (POSIX) и ``input``.

    Не-TTY (пайп, тест, ``chernysh chat < file``) — всегда ``input``:
    ``prompt_toolkit`` перерисовывает строку ввода, а §11 требует вывода без
    перерисовок; плюс в не-TTY он не умеет читать до EOF.

    Args:
        history: файл истории ввода.

    Returns:
        Функция ``(prompt) -> строка``; на EOF — :exc:`EOFError`.
    """
    if not sys.stdin.isatty():
        return input
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.completion import WordCompleter

        session: PromptSession[str] = PromptSession(
            history=file_history(history),
            completer=WordCompleter([f"/{cmd.name}" for cmd in commands()]),
            complete_while_typing=False,
        )
    except Exception:  # noqa: BLE001
        # Нет оконного буфера (prompt_toolkit бросает свой класс вне OSError) или
        # нет библиотеки: историю теряем, чат запускается — §11 важнее истории.
        return input

    def read(prompt: str) -> str:
        return session.prompt(prompt)

    return read


#: сколько секунд ждём договорённости стрима, завершив ход (§11)
PRINT_DRAIN_S = 1.0

#: экранированные последовательности ANSI (цвет, курсор) — см. :func:`plain`
_ANSI = re.compile(r"\x1b\[[0-9;?]*[0-9A-Za-z]")


def plain(text: str) -> str:
    """Сбросить ANSI-коды, если задан `NO_COLOR` (§5).

    Сам Chernysh цвет не печатает (§11) — функция держит это обещание, если
    код или зависимость на нашем пути вывода (``_emit``, ``Chat._print``)
    всё-таки его добавят. Помощь `typer` раскрашивает только живой терминал,
    и `rich` уважает `NO_COLOR` сам, до того как текст дойдёт сюда.
    """
    if not os.environ.get("NO_COLOR"):
        return text
    return _ANSI.sub("", text)


def use_utf8(stream: TextIO) -> None:
    """Кириллица в Windows Terminal: просим UTF-8 там, где поток это умеет."""
    with contextlib.suppress(Exception):
        stream.reconfigure(encoding="utf-8")


#: значения `FORCE_COLOR`, которые означают «цвета нет» (конвенция force-color)
COLOR_OFF = frozenset({"", "0", "false", "no", "off"})


def quiet_color_env() -> None:
    """`FORCE_COLOR=0` — это «не красить», а не «красить вопреки запрету» (§11).

    `rich` считает сам факт переменной разрешением печатать ANSI и при этом
    игнорирует `NO_COLOR` (§5). На практике это стоит пользователю половины
    справки: `chat --help` выходит раскрашенным, а в 80 колонок из него вырезаются
    имена опций — скринридер читает не полный список флагов. Убираем переменную при
    «выключенных» значениях, чтобы решением оставался `NO_COLOR`.
    """
    raw = os.environ.get("FORCE_COLOR")
    if raw is not None and raw.strip().lower() in COLOR_OFF:
        del os.environ["FORCE_COLOR"]


def _watch_ctrl_c(handler: Callable[[int, FrameType | None], None]) -> Any:
    """Поставить обработчик SIGINT; вернуть прежний (``None`` — не получилось)."""
    try:
        return signal.signal(signal.SIGINT, handler)
    except (OSError, RuntimeError, ValueError):  # не главный поток, нет сигнала
        return None


def _release_ctrl_c(previous: Any) -> None:
    if previous is None:
        return
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        signal.signal(signal.SIGINT, previous)


def _stdin_tty() -> bool:
    stream = sys.stdin
    try:
        return bool(stream and stream.isatty())
    except ValueError:  # закрытый поток после перенаправления
        return False


def _escape_key() -> bool:  # pragma: no cover - зависит от терминала
    """Один неблокирующий опрос клавиатуры: ``Esc`` или нет."""
    if sys.platform == "win32":
        import msvcrt

        if msvcrt.kbhit():
            return msvcrt.getwch() == "\x1b"
        return False
    import select
    import termios
    import tty

    fd = sys.stdin.fileno()
    try:
        saved = termios.tcgetattr(fd)
    except termios.error:
        return False
    try:
        tty.setcbreak(fd)
        ready, _, _ = select.select([sys.stdin], [], [], 0)
        return bool(ready) and sys.stdin.read(1) == "\x1b"
    except (termios.error, OSError):
        return False
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


@dataclass
class Chat:
    """Диалог в терминале: строка ввода → ход агента → печать по предложениям.

    Args:
        agent: цикл §6.1 с чанкером; его шина и печатается, и озвучивается.
        sessions: хранилище диалогов (§6.3).
        settings: активный конфиг (речь, модель, локаль).
        tr: переводчик строк интерфейса (§17.5).
        out: куда печатать; по умолчанию stdout.
        announcer: очередь речи или ``None`` — когда говорит скринридер.
        reader: функция чтения строки с приглашением.
        escape: фабрика наблюдателя за ``Esc``.
        history: файл истории ввода; пусто — не вести.
        export_dir: куда писать ``/save`` (§6.3); пусто — :func:`config.data_dir`.
        session: id диалога, с которого начинаем (``chernysh resume``); пусто — новый.
        stream: стримить ответ; ``False`` — печатать целиком (§4.1).
        runtime: исполнитель инструментов (§7); ``None`` — инструментов нет.
    """

    agent: Agent
    sessions: Sessions
    settings: Settings
    tr: Translator
    out: TextIO = field(default_factory=lambda: sys.stdout)
    announcer: Announcer | None = None
    reader: Reader = input
    escape: Callable[[], Observer] = NullObserver
    history: str | Path = ""
    export_dir: str | Path = ""
    session: str = ""
    stream: bool = True
    runtime: ToolRuntime | None = None

    def __post_init__(self) -> None:
        self._session = self.session
        #: ход отменили мы (Escape, /stop, Ctrl+C) — печать это учитывает
        self._cancel_requested = False
        self._answer = ""
        self._running: asyncio.Task[object] | None = None
        #: наблюдатель текущего хода — через него подтверждение видит Escape (§7)
        self._observer: Observer | None = None
        self._speaker = (
            EventSpeaker(self.announcer, tr=self.tr) if self.announcer is not None else None
        )

    # --- сборка -------------------------------------------------------------

    @classmethod
    def create(
        cls,
        settings: Settings | None = None,
        *,
        out: TextIO | None = None,
        reader: Reader | None = None,
        sessions: Sessions | None = None,
        registry: ProviderRegistry | None = None,
        speech: bool | None = None,
        escape: Callable[[], Observer] | None = None,
        history: str | Path | None = None,
        session: str = "",
        model: str = "",
        stream: bool = True,
        tools: bool = True,
        sandbox: str = "",
        approve: str = "",
    ) -> Chat:
        """Собрать line-mode из конфига.

        Args:
            settings: конфиг; ``None`` — :func:`config.load_settings`.
            out: куда печатать.
            reader: чем читать строку.
            sessions: готовое хранилище (тесты); иначе по пути из конфига.
            registry: готовые провайдеры; иначе по профилю.
            speech: принудительно включить/выключить речь; ``None`` — по §11
                (при ``sr`` молчим, чтобы не дублировать скринридер).
            escape: подставной наблюдатель за ``Esc``.
            history: файл истории; ``None`` — ``state_dir()/history``.
            session: id диалога для продолжения (§6.3); пусто — новый.
            model: модель вместо значения профиля (§5).
            stream: ``False`` — отвечать без стрима.
            tools: ``False`` — работать без инструментов (§7).
            sandbox: корень песочницы вместо `agent.sandbox_root` из конфига.
            approve: `always|writes|never` вместо значения конфига (§5).

        Returns:
            :class:`Chat`, готовый к :meth:`run`.
        """
        conf = settings if settings is not None else load_settings()
        if model:
            conf = conf.with_model(model)
        tr = translator(conf.ui.locale)
        store = sessions if sessions is not None else Sessions(data_db_path())
        providers = (
            registry if registry is not None else ProviderRegistry(conf, cache=SettingCache(store))
        )
        talker = None
        if speech is True or (speech is None and conf.speech.source == "tts"):
            talker = cls.make_announcer(conf, tr)
        chat = cls(
            agent=Agent(store, providers, tr=tr, splitter=Chunker(), stream=stream),
            sessions=store,
            settings=conf,
            tr=tr,
            out=out if out is not None else sys.stdout,
            announcer=talker,
            reader=reader if reader is not None else make_reader(state_dir() / "history"),
            escape=escape if escape is not None else TtyObserver,
            history=state_dir() / "history" if history is None else history,
            export_dir=data_dir() / "exports",
            session=session,
        )
        if tools:
            chat.enable_tools(sandbox=sandbox, approve=approve)
        return chat

    def enable_tools(self, *, sandbox: str | Path = "", approve: str = "") -> ToolRuntime:
        """Подключить инструменты §7 к циклу агента.

        Песочница берётся из `agent.sandbox_root` (§5), подтверждение — из
        `agent.approve`; вызывается один раз при сборке :meth:`create`.

        Args:
            sandbox: каталог вместо значения конфига.
            approve: `always|writes|never` вместо значения конфига.

        Returns:
            Рантайм, который теперь исполняет вызовы модели.
        """
        root = Path(sandbox or self.settings.agent.sandbox_root).expanduser().resolve()
        runtime = ToolRuntime(
            default_tools(self.tr),
            ToolContext(
                sandbox=root,
                tr=self.tr,
                env=clean_env(),
                timeout_s=self.settings.agent.tool_timeout_s,
            ),
            bus=self.agent.bus,
            approver=self._approve,
            approve_mode=approve or self.settings.agent.approve,
        )
        self.runtime = runtime
        self.agent.runtime = runtime
        return runtime

    def _approve(self, request: ApprovalRequest) -> Decision:
        """Спросить разрешение строкой ввода (§7); Esc и конец файла — «нет».

        Рантайм зовёт это из рабочего потока, поэтому печать идёт через
        :meth:`_say` (она же озвучивает вопрос), а чтение блокирует только
        этот поток, не цикл событий.
        """
        self._say(self.tr.t("speech.approval", title=request.title, detail=request.detail))
        for line in request.lines:
            self._print(line)
        observer = self._observer
        if observer is not None and observer.pressed:
            # Escape нажат, пока вопрос печатался: тот же «нет», что и в §9
            self._print(self.tr.t("approval.esc"))
            return "no"
        try:
            answer = self.reader(self.tr.t("approval.prompt"))
        except EOFError:
            return "no"
        if observer is not None and observer.pressed:
            self._print(self.tr.t("approval.esc"))
            return "no"
        return cast("Decision", answer.strip().lower())

    @staticmethod
    def make_announcer(conf: Settings, tr: Translator) -> Announcer | None:
        """Речь по §8; если бэкенд не поднялся — line-mode живёт без неё."""
        try:
            backend = pick_backend(
                override=conf.speech.backend,
                log_path=speech_log_path(),
                rate=conf.speech.rate,
            )
        except BackendUnavailable:
            return None
        announcer = Announcer(backend, tr=tr, verbosity=conf.speech.verbosity, auto_drain=False)
        # Очередь гоняет фоновый поток: реплика не имеет права ждать следующего
        # куска стрима или ввода (§11, §8 правило 3). Поэтому auto_drain=False —
        # говорит поток, а не цикл вывода.
        announcer.start()
        return announcer

    # --- цикл ---------------------------------------------------------------

    def run(self) -> int:
        """Интерактивный цикл до ``/quit``, EOF или Ctrl+C; вернуть код выхода."""
        return self._loop(self.arun())

    def one_shot(self, text: str) -> int:
        """Один ход синхронно — точкой входа для ``chernysh ask`` (§11)."""
        return self._loop(self.once(text))

    def _loop(self, awaitable: Coroutine[Any, Any, int]) -> int:
        """Прогнать coro и не потерять исход при Ctrl+C.

        ``KeyboardInterrupt``, поднятый внутри задачи, asyncio не отдаёт
        ``await``: он выкидывает из ``run_forever`` и убивает loop, поэтому
        обработчики в корутинах до него не доживают (§6.1).
        """
        try:
            return asyncio.run(awaitable)
        except KeyboardInterrupt:
            self._print(self.tr.t("speech.cancelled"))
            with contextlib.suppress(Exception):
                self.close()
            return EXIT_CANCELLED

    def _setup_hint(self) -> str | None:
        """Подсказка первого запуска — её обязан слышать тот, кто не видит экран.

        §13 П‑1 шаг 1: «первый запуск без конфига → озвученная подсказка». Строка
        одна на случай: конфиг не создан, или профиль требует секрет, которого
        нет. Для локального OpenAI-совместимого сервера пустой ключ легален
        (§5), поэтому его не трогаем.
        """
        if self.settings.loaded_from is None:
            return self.tr.t("chat.no_config")
        name = self.settings.active_name()
        profile = self.settings.providers.get(name)
        if (
            profile is not None
            and profile.kind == "gigachat"
            and not get_secret(name, self.settings)
        ):
            return self.tr.t("chat.no_secret", name=name)
        return None

    async def arun(self) -> int:
        """Асинхронная часть :meth:`run` — одна, чтобы тесты не плодили loop."""
        use_utf8(self.out)
        quiet_color_env()
        self._open_history()
        # §13 П‑1 шаг 1: подсказка первого запуска не только видима, но и слышна
        self._say(
            self.tr.t(
                "chat.hello",
                name=self.settings.provider.active,
                model=self._model(),
            )
        )
        code = EXIT_OK
        hint = self._setup_hint()
        if hint is not None:
            self._say(hint)
        try:
            while True:
                try:
                    line = await asyncio.to_thread(self.reader, self.tr.t("cli.prompt"))
                except EOFError:
                    break
                except KeyboardInterrupt:
                    self._print(self.tr.t("cli.interrupt"))
                    continue
                outcome = await self.handle(line)
                if outcome == QUIT:
                    break
                if outcome == "cancelled":
                    code = EXIT_CANCELLED
        finally:
            await self._release()
            self.close()
        return code

    async def once(self, text: str) -> int:
        """Один ход и выход — так же печатает ``chernysh ask`` (§11)."""
        use_utf8(self.out)
        quiet_color_env()
        self._open_history()
        outcome = await self._turn(text)
        await self._release()
        self.close()
        if outcome == "cancelled":
            return EXIT_CANCELLED
        return EXIT_FAIL if outcome == "error" else EXIT_OK

    def _stop_now(self) -> None:
        """Отменить текущий ход: тот же путь, что у ``/stop`` и Escape."""
        if self._running is not None:
            self._cancel_requested = True
            self._running.cancel()

    async def handle(self, line: str) -> str | None:
        """Обработать строку ввода: слэш-команда §9 или реплика."""
        text = line.strip()
        if not text:
            return None
        parsed = resolve_cmd(text)
        if parsed is not None:
            return await self._command(*parsed)
        if text.startswith("/"):
            self._fail("chat.unknown_command", name=text.split()[0])
            return None
        return await self._turn(text)

    async def _release(self) -> None:
        """Отпустить кэш HTTP-клиентов реестра (§2: жизненный цикл адаптеров)."""
        with contextlib.suppress(Exception):
            await self.agent.registry.aclose()

    def close(self) -> None:
        """Закрыть речь и хранилище; повторный вызов безвреден."""
        if self.announcer is not None:
            self.announcer.stop()
            self.announcer.close()
        self.sessions.close()

    # --- ход ----------------------------------------------------------------

    async def _turn(self, text: str, *, explain: bool = False) -> str | None:
        """Спросить модель, печатая предложения по мере их появления."""
        dialog = await in_thread(self._dialog)
        queue = self.agent.bus.subscribe()
        ears = self.agent.bus.subscribe() if self._speaker is not None else None
        printer = asyncio.create_task(self._print_stream(queue))
        talker = (
            asyncio.create_task(self._speak_stream(ears)) if self._speaker is not None else None
        )
        observer = self.escape()
        observer.start()
        self._observer = observer
        if self.runtime is not None:
            # события §3 и история идут к одному диалогу — рантайм должен знать id
            self.runtime.ctx.session_id = dialog
        ask: Callable[[str, str], Awaitable[object]] = self.agent.ask
        explain_turn: Callable[[str], Awaitable[object]] = self.agent.explain
        task = asyncio.create_task(explain_turn(dialog) if explain else ask(dialog, text))
        self._running = task
        outcome: str | None = None
        try:
            while not task.done():
                await asyncio.sleep(ESC_POLL_S)
                if observer.pressed:
                    self._stop_now()
                    outcome = "cancelled"
                    break
            try:
                turn = await task
            except asyncio.CancelledError:
                self._cancel_requested = True
                outcome = "cancelled"
            except KeyboardInterrupt:
                # Ctrl+C внутри стрима: агент сам напечатал «Остановлено.»
                outcome = "cancelled"
            except ProviderError:
                # §3: фразу об ошибке печатает подписчик на шине — цикл не роняем
                outcome = "error"
            else:
                self._answer = turn.text
                if not turn.text and turn.ok:
                    self._print(self.tr.t("cli.no_response"))
                if turn.finish_reason == "cancelled":
                    outcome = "cancelled"
            await self._drain(printer, dialog)
        finally:
            observer.stop()
            self._running = None
            if talker is not None:
                talker.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await talker
            self.agent.bus.unsubscribe(queue)
            if ears is not None:
                self.agent.bus.unsubscribe(ears)
        return outcome

    async def _drain(self, printer: asyncio.Task[None], session_id: str) -> None:
        """Закрыть печать хода и не ждать стрим вечно (§3, §11).

        Ход уже закончился, а `done` мог и не прийти: сервер оборвал стрим, круг
        инструментов сошёл на нет. Тогда чат досылает его сам — иначе недосказанное
        предложение остаётся в чанкере, а печатающий поток ждёт бесконечно, и
        терминал замирает без ввода и без `Esc` (§11 считает это нарушением
        инварианта, а не мелким багом). Остаток строки допечатывается вручную.
        """
        if not printer.done():
            await self.agent.bus.emit("done", session_id, finish_reason="stop")
        with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
            await asyncio.wait_for(printer, PRINT_DRAIN_S)
        if not printer.done():
            printer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await printer

    async def _print_stream(self, queue: asyncio.Queue[object]) -> None:
        """Печать порциями по предложениям (§11), пока стрим не кончится."""
        first = True
        while True:
            event = await queue.get()
            payload: dict[str, object] = getattr(event, "payload", {})
            match getattr(event, "type", ""):
                case "sentence":
                    line = str(payload.get("text", ""))
                    self._print(f"{self.tr.t('cli.answer')}{line}" if first else line)
                    first = False
                case "notice":
                    # ADR-0013: деградация профиля — строкой статуса, репликой не считается
                    self._print(str(payload.get("text", "")))
                case "error":
                    spoken = str(payload.get("spoken", ""))
                    self._print(f"{self.tr.t('cli.error_prefix')}{spoken}")
                case "done":
                    reason = str(payload.get("finish_reason", ""))
                    if reason == "cancelled":
                        # §11: отмену видно словами, а не только кодом выхода
                        self._print(
                            self.tr.t("cli.request_cancelled")
                            if self._cancel_requested
                            else self.tr.t("speech.cancelled")
                        )
                        if not first:
                            self._print(self.tr.t("cli.partial_saved"))
                        return
                    if reason != "tool_calls":
                        return
                    # §6.1: это был круг с инструментом — впереди ещё один стрим,
                    # поэтому печать не заканчиваем и префикс не повторяем.

    async def _speak_stream(self, queue: asyncio.Queue[object] | None) -> None:
        """Озвучивать стрим в очередь речи (при ``sr`` её нет — молчим, §11)."""
        assert self._speaker is not None and queue is not None
        while True:
            self._speaker.submit(await queue.get())

    # --- команды ------------------------------------------------------------

    async def _command(self, command: Command, args: tuple[str, ...]) -> str | None:
        """Выполнить слэш-команду §9; вернуть :data:`QUIT` при выходе."""
        match command.action:
            case Action.HELP:
                self._print(*help_lines("cli", self.tr))
            case Action.NEW_DIALOG:
                self._session = await in_thread(self.sessions.create, model=self._model())
                self._answer = ""
                self._say(self.tr.t("cli.new_dialog"))
            case Action.SESSIONS:
                return await self._sessions(args)
            case Action.PROVIDERS:
                await in_thread(self._pick, command.name, args)
            case Action.STOP:
                self._stop()
            case Action.REPEAT:
                self._repeat()
            case Action.SAVE:
                await in_thread(self._save, args)
            case Action.SPEECH_SOURCE:
                self._speech(args)
            case Action.VERBOSITY:
                self._verbosity(args)
            case Action.EXPLAIN:
                return await self._turn(self.tr.t("agent.explain"), explain=True)
            case Action.STATUS:
                self._print(*await in_thread(self.status_lines))
            case Action.SHOW_KEY:
                self._key(args)
            case Action.TOOLS:
                self._tools_cmd(args)
            case Action.ALLOW:
                self._permission(Action.ALLOW, args)
            case Action.DENY:
                self._permission(Action.DENY, args)
            case Action.QUIT:
                self._say(self.tr.t("chat.bye"))
                return QUIT
        return None

    def tool_state_line(self) -> str:
        """Одна строка ``/status`` про инструменты: есть/нет и разрешения (§7)."""
        if self.runtime is None:
            return self.tr.t("chat.tools_short_off")
        allowed = sorted(self.runtime.allowed)
        if allowed:
            return self.tr.t("chat.tools_short_on", names=", ".join(allowed))
        return self.tr.t("chat.tools_short_ask")

    def _tools_cmd(self, args: tuple[str, ...]) -> None:
        """`/tools` — список и разрешения; `/tools on|off` — включить/выключить (§7)."""
        match args[0].lower() if args else "":
            case "on" if self.runtime is None:
                self.enable_tools()
            case "off" if self.runtime is not None:
                self.agent.runtime = self.runtime = None
        if self.runtime is None:
            self._say(self.tr.t("chat.tools_off"))
            return
        rows = [f"{name}: {self._tool_state_word(name)}" for name in self.runtime.names()]
        self._say(self.tr.t("chat.tools_on", names="; ".join(rows)))

    def _tool_state_word(self, name: str) -> str:
        """Как инструмент спрашивает: `/allow` снял вопрос (§7)."""
        key = "chat.tool_state_allowed" if name in self.runtime_allowed() else "chat.tool_state_ask"
        return self.tr.t(key)

    def runtime_allowed(self) -> set[str]:
        """Разрешения текущего рантайма; пусто — если инструментов нет."""
        return self.runtime.allowed if self.runtime is not None else set()

    def _permission(self, action: Action, args: tuple[str, ...]) -> None:
        """/allow и /deny — разрешение на весь диалог (§7)."""
        if self.runtime is None:
            self._fail("chat.tools_disabled")
            return
        if not args:
            self._fail("chat.need_tool")
            return
        name = args[0].lower()
        allowed = action is Action.ALLOW
        if name == "run_shell" and allowed:
            self._fail("chat.tool_shell_locked")
            return
        done = self.runtime.allow(name) if allowed else self.runtime.deny(name)
        if not done:
            self._fail("chat.tool_unknown", name=name)
            return
        self._say(self.tr.t("chat.tool_allowed" if allowed else "chat.tool_denied", name=name))

    async def _sessions(self, args: tuple[str, ...]) -> str | None:
        """/sessions — список, /open N — переключиться."""
        if args:
            return await in_thread(self._open, args[0])
        rows = await in_thread(self.sessions.dialogs, limit=20)
        if not rows:
            self._say(self.tr.t("chat.no_dialogs"))
            return None
        for index, row in enumerate(rows, start=1):
            mark = "*" if row.id == self._session else " "
            self._print(f"{mark} {index}. {row.title or self.tr.t('chat.untitled')}")
        return None

    def _open(self, raw: str) -> str | None:
        """Переключить диалог по номеру из списка или по id."""
        rows = self.sessions.dialogs(limit=20)
        index = 0
        with contextlib.suppress(ValueError):
            index = int(raw)
        if 1 <= index <= len(rows):
            self._session = rows[index - 1].id
        else:
            found = self.sessions.get(raw)
            if found is None:
                self._fail("chat.no_dialog", name=raw)
                return None
            self._session = found.id
        count = len(self.sessions.entries(self._session))
        self._say(self.tr.t("chat.dialog_opened", n=count))
        return None

    def _pick(self, kind: str, args: tuple[str, ...]) -> None:
        """/model X и /provider X — сменить модель или профиль (§9)."""
        if not args:
            self._fail("chat.need_name", cmd=f"/{kind}")
            return
        name = args[0]
        if kind == "model":
            profile = self.settings.providers.get(self.settings.provider.active)
            if profile is None:
                self._fail("chat.no_profile", name=self.settings.provider.active)
                return
            profile.model = name
            self.agent.registry.forget()
            self._say(self.tr.t("chat.model_now", name=name))
            return
        if name not in self.settings.providers:
            self._fail("chat.no_profile", name=name)
            return
        self.settings.provider.active = name
        self.agent.registry.select(name)
        self._say(self.tr.t("chat.provider_now", name=name))

    def _stop(self) -> None:
        """/stop — отменить ход; без хода говорит, что останавливать нечего."""
        if self._running is None:
            self._say(self.tr.t("chat.nothing_to_stop"))
            return
        self._stop_now()

    def _repeat(self) -> None:
        """/repeat — повторить последний ответ текстом и в очередь речи (§9)."""
        if not self._answer:
            self._say(self.tr.t("chat.nothing_to_repeat"))
            return
        self._print(self.tr.t("cli.answer") + self._answer)
        if self.announcer is not None:
            self.announcer.announce(self._answer, priority="urgent", pane=None)

    def _save(self, args: tuple[str, ...]) -> None:
        """/save [md|txt|html] — выгрузить диалог в файл (§6.3)."""
        fmt: ExportFormat = "md"
        if args and args[0] in FORMATS:
            fmt = args[0]  # type: ignore[assignment]
        sid = self._dialog()
        session = self.sessions.get(sid)
        if session is None:
            self._fail("chat.nothing_to_save")
            return
        body = render_export(session, self.sessions.entries(sid), fmt, self.settings.ui.locale)
        folder = Path(self.export_dir) if self.export_dir else data_dir()
        path = folder / export_name(session, fmt)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(mask_secrets(body), encoding="utf-8", newline="\n")
        self._say(self.tr.t("chat.saved", path=str(path)))

    def _speech(self, args: tuple[str, ...]) -> None:
        """/speak on|off|answer|trace — что озвучивать (§8, F7)."""
        wanted = args[0].lower() if args else ""
        table: dict[str, str] = {
            "on": "answer",
            "answer": "answer",
            "trace": "trace",
            "off": "off",
            "sr": "sr",
        }
        if wanted not in table:
            self._fail("chat.need_speech_mode")
            return
        if wanted == "sr":
            self.settings.speech.source = "sr"
            if self.announcer is not None:
                self.announcer.set_enabled(False)
            self._say(self.tr.t("chat.speech_sr"))
            return
        if self.announcer is None:
            self.announcer = self.make_announcer(self.settings, self.tr)
            if self.announcer is not None:
                self._speaker = EventSpeaker(self.announcer, tr=self.tr)
        if self.announcer is None:
            self._fail("chat.no_speech_backend")
            return
        self.settings.speech.source = "tts"
        self.announcer.set_enabled(True)
        self.announcer.set_source(table[wanted])  # type: ignore[arg-type]
        self._say(self.tr.t("chat.speech_now", mode=wanted))

    def _verbosity(self, args: tuple[str, ...]) -> None:
        """/verbosity brief|normal|detailed — про латиницу и пути (§8, п. 5).

        Слова — из ТЗ §5; «full» принимается как синоним «detailed», чтобы
        не заучивать четвёртое значение.
        """
        alias: dict[str, str] = {
            "brief": "brief",
            "normal": "normal",
            "detailed": "detailed",
            "full": "detailed",
        }
        wanted = args[0].lower() if args else ""
        if wanted not in alias:
            self._fail("chat.need_verbosity")
            return
        self.settings.speech.verbosity = alias[wanted]  # type: ignore[assignment]
        if self.announcer is not None:
            self.announcer.set_verbosity(alias[wanted])  # type: ignore[arg-type]
        self._say(self.tr.t("chat.verbosity_now", mode=wanted))

    def _key(self, args: tuple[str, ...]) -> None:
        """/key F7 — что делает клавиша: помогает выучить карту (§9)."""
        if not args:
            self._fail("chat.need_key")
            return
        action = resolve(args[0], "cli")
        if action is None:
            self._fail("chat.unknown_key", key=args[0])
            return
        self._say(f"{args[0]} — {key_hint(action, self.tr)}")

    def status_lines(self) -> tuple[str, ...]:
        """Строки ``/status``: профиль, модель, речь, диалог, локали (§9)."""
        speech = self.settings.speech.source
        if self.announcer is not None and self.announcer.source == "trace":
            speech = "trace"
        count = len(self.sessions.entries(self._dialog()))
        return (
            self.tr.t(
                "chat.status_provider", name=self.settings.provider.active, model=self._model()
            ),
            self.tr.t(
                "chat.status_speech",
                mode=speech,
                verbosity=self.settings.speech.verbosity,
            ),
            self.tr.t("chat.status_dialog", id=self._session or "-", n=count),
            self.tr.t("chat.status_locale", locale=self.settings.ui.locale),
            self.tr.t("chat.status_tools", state=self.tool_state_line()),
        )

    # --- мелочь -------------------------------------------------------------

    def _dialog(self) -> str:
        """Id текущего диалога; первый ход создаёт его (§6.3 — история и у ``ask``)."""
        if not self._session:
            self._session = self.sessions.create(model=self._model())
        return self._session

    def _model(self) -> str:
        profile = self.settings.providers.get(self.settings.provider.active)
        return profile.model if profile is not None else ""

    def _open_history(self) -> None:
        """Запасной путь истории: ``readline`` (POSIX), если ``prompt_toolkit`` нет (§11)."""
        path = Path(self.history) if self.history else None
        if path is None:
            return
        try:
            import readline
        except ImportError:  # pragma: no cover - Windows сборка без readline
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            readline.read_history_file(str(path))
        readline.set_history_length(HISTORY_LIMIT)
        with contextlib.suppress(OSError):
            readline.write_history_file(str(path))

    def _print(self, *lines: str) -> None:
        """Append в stdout без управления курсором (§11)."""
        for line in lines:
            print(plain(line), file=self.out, flush=True)

    def _say(self, text: str) -> None:
        """Команда отвечает и текстом, и речью — из одного источника (§9)."""
        self._print(text)
        if self.announcer is not None:
            self.announcer.announce(text, priority="urgent")

    def _fail(self, key: str, **params: object) -> None:
        """Ошибка по §11: префикс, объяснение, действие."""
        body = self.tr.t(key, **params)
        self._print(f"{self.tr.t('cli.error_prefix')}{body}")
        if self.announcer is not None:
            self.announcer.announce(body, priority="urgent")
