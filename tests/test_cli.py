"""Дымные проверки CLI: ``ask``, ``doctor``, ``config`` (ТЗ §16, DoD Ф0).

Сеть не используется: реестр подменяется транспортом из ``tests.helpers``,
локальный сервер — закрытый порт discard (9), на нём ``doctor`` честно краснеет.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from chernysh import __version__
from chernysh.__main__ import EXIT_FAIL, _auth_rows, app
from chernysh.config import ProviderProfile, data_db_path
from chernysh.core.openai_compat import OpenAICompatProvider
from chernysh.core.provider import ProviderError
from chernysh.core.registry import ProviderRegistry
from chernysh.core.session import Sessions
from chernysh.frontends.cli import file_history, make_reader, plain, quiet_color_env
from chernysh.i18n import translator
from tests.helpers import ScriptedServer, run, sse_response, sse_text

CONFIG = """
[provider]
active = "local"

[providers.local]
kind = "openai"
base_url = "http://127.0.0.1:9/v1"
model = "qwen2.5:14b"
supports = ["stream"]

[providers.gigachat]
kind = "gigachat"
model = "GigaChat-2"
"""
UNREACHABLE = "http://127.0.0.1:9/v1"

#: вымышленный секрет: если он мелькнёт в выводе, тест падает (§1.2.5)
SECRET = "s3cr3t-never-echoed"


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def app_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Конфиг во временном каталоге + указатель ``CHERNYSH_CONFIG``.

    Каталоги данных и состояния тоже уходят в ``tmp_path``: ``chat`` и ``ask``
    пишут ``data.db`` и историю ввода, и тесты не должны трогать профиль
    пользователя (§13 П-1).
    """
    path = tmp_path / "config.toml"
    path.write_text(CONFIG, encoding="utf-8")
    monkeypatch.setenv("CHERNYSH_CONFIG", str(path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    return path


@pytest.fixture
def local_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[ScriptedServer]:
    """Подменить построение адаптера: запросы уходят в MockTransport."""
    # `repeat_last`: чат по умолчанию с инструментами, значит первым приходит
    # пробный запрос §4.4 — он должен получить тот же ответ, а не ловить пустоту
    server = ScriptedServer([sse_response(sse_text("openai_text"))], repeat_last=True)
    monkeypatch.setattr(ProviderRegistry, "_build", _builder(server))
    yield server


@pytest.fixture
def broken_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[ScriptedServer]:
    """Сервер, который недоступен на всех попытках (проверка «Ошибка:» в выводе)."""
    server = ScriptedServer([_unavailable() for _ in range(4)])
    monkeypatch.setattr(ProviderRegistry, "_build", _builder(server))
    yield server


def _builder(server: ScriptedServer) -> object:
    def _build(self: ProviderRegistry, name: str, profile: object) -> OpenAICompatProvider:
        client = httpx.AsyncClient(base_url=UNREACHABLE, transport=server.transport)
        return OpenAICompatProvider(
            name=name,
            profile=profile,  # type: ignore[arg-type]
            secret="",
            client=client,
            rng=lambda: 0.0,
        )

    return _build


def _unavailable() -> httpx.Response:
    return httpx.Response(
        503,
        json={"error": {"message": "upstream down"}},
        headers={"content-type": "application/json"},
    )


def test_version_prints_version(runner: CliRunner, app_config: Path) -> None:
    # Act
    result = runner.invoke(app, ["version"])

    # Assert
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__


def test_ask_without_prompt_explains_usage(runner: CliRunner, app_config: Path) -> None:
    # Act
    result = runner.invoke(app, ["ask"], input="")

    # Assert: подсказка человеческим языком, а не трейсбек (§17.6)
    assert result.exit_code == 1
    assert "stdin" in result.stdout


def test_ask_streams_answer_from_local_server(
    runner: CliRunner, app_config: Path, local_server: ScriptedServer
) -> None:
    # Act
    result = runner.invoke(app, ["ask", "Привет", "--provider", "local"])

    # Assert: стрим напечатан целиком, по предложениям (DoD Ф0)
    assert result.exit_code == 0
    assert "Привет." in result.stdout
    assert "Как дела?" in result.stdout


def test_ask_prints_spoken_error_without_traceback(
    runner: CliRunner, app_config: Path, broken_server: ScriptedServer
) -> None:
    # Act
    result = runner.invoke(app, ["ask", "Привет"])

    # Assert: «Ошибка:» + человеческая фраза, без трейсбека (§11, §17.6)
    assert result.stdout.startswith("Ошибка:")
    assert "Сервис недоступен" in result.stdout
    assert "Traceback" not in result.stdout


def test_console_streams_are_asked_for_utf8_before_any_command(
    runner: CliRunner, app_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без UTF-8 в Windows-консоли приёмка П‑1 читает кракозябры, а не речь (§11)."""
    # Arrange
    seen: list[object] = []
    monkeypatch.setattr("chernysh.frontends.cli.use_utf8", seen.append)

    # Act
    runner.invoke(app, ["version"])

    # Assert: stdout и stderr до тела команды, плюс stdin — иначе пайп с
    # кириллицой попадает в историю и в выгрузку битым (§6.3)
    assert len(seen) == 3
    assert seen[0] is not seen[1] is not seen[2]
    assert all(hasattr(stream, "read") or hasattr(stream, "write") for stream in seen)


def test_console_script_goes_through_main() -> None:
    """Точка входа обязана звать `main`, а не `app`: иначе UTF-8 не ставится (§11)."""
    # Arrange
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"

    # Act
    entry = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["scripts"]["chernysh"]

    # Assert: `app` печатает справку группы мимо callback, и кириллица уходит в OEM
    assert entry == "chernysh.__main__:main"


def test_group_help_stays_readable_in_an_oem_console(app_config: Path) -> None:
    """Справку группы Typer печатает без callback команд — UTF-8 нужен раньше (§11)."""
    # Arrange
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-m", "chernysh", "--help"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "cp1251", "CHERNYSH_CONFIG": str(app_config)},
        check=False,
    )

    # Act / Assert: ни байтов вне UTF-8, ни потерь, ни подстановок
    assert "\ufffd" not in result.stdout, result.stdout
    assert "доступный" in result.stdout, result.stdout


def test_doctor_reports_unreachable_local_server(runner: CliRunner, app_config: Path) -> None:
    # Act
    result = runner.invoke(app, ["doctor"])

    # Assert: ненулевой код и понятная фраза (ТЗ §5, DoD Ф0)
    assert result.exit_code == 1
    assert UNREACHABLE in result.stdout


def test_doctor_covers_required_checks(runner: CliRunner, app_config: Path) -> None:
    # Act
    result = runner.invoke(app, ["doctor"])

    # Assert: строки отчёта из §5 присутствуют, каждая — отдельной строкой (§11)
    for label in (
        "Версия:",
        "ОС:",
        "Python:",
        "Файл конфига:",
        "CA-бандл:",
        "Keyring:",
        "Активный профиль:",
        "Доступность адреса:",
        "Речь:",
        "История:",
        "Кэш пробы:",
    ):
        assert any(line.startswith(label) for line in result.stdout.splitlines()), label


def test_doctor_says_the_probe_cache_is_empty(runner: CliRunner, app_config: Path) -> None:
    """§4.4: пока пробы не было, доктор это говорит, а не молчит."""
    # Act
    result = runner.invoke(app, ["doctor"])

    # Assert
    line = next(row for row in result.stdout.splitlines() if row.startswith("Кэш пробы:"))
    assert "capabilities:" in line
    assert "проба ещё не выполнялась" in line


def test_doctor_names_the_detected_screen_reader(
    runner: CliRunner, app_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§5: доктор говорит, обнаружен ли скринридер — а не верит конфигу на слово."""
    # Arrange
    monkeypatch.setattr("chernysh.__main__.screen_reader", lambda: "nvda")
    monkeypatch.setattr("chernysh.__main__.nvda_installed", lambda: True)

    # Act: ``source`` по умолчанию ``sr`` — говорит диктор, Chernysh молчит (§11)
    result = runner.invoke(app, ["doctor"])

    # Assert
    assert "Речь: читает экран: NVDA" in result.stdout


def test_doctor_says_so_when_the_nvda_client_library_is_missing(
    runner: CliRunner, app_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0018: NVDA читает терминал, но speakText без библиотеки невозможен.

    Строка обязана быть красной: «диктор есть» и «канал речи есть» — разные
    вещи, и пользователь приёмки П-1 должен видеть, что именно не работает.
    """
    # Arrange
    monkeypatch.setattr("chernysh.__main__.screen_reader", lambda: "nvda")
    monkeypatch.setattr("chernysh.__main__.nvda_installed", lambda: False)

    # Act
    result = runner.invoke(app, ["doctor"])

    # Assert
    assert "nvdaControllerClient64.dll не найдена" in result.stdout
    assert result.exit_code == EXIT_FAIL


def test_doctor_admits_there_is_no_screen_reader(
    runner: CliRunner, app_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: конфигурация просит ``sr``, а диктора нет — об этом надо сказать
    monkeypatch.setattr("chernysh.__main__.screen_reader", lambda: "")
    monkeypatch.setattr("chernysh.__main__.nvda_installed", lambda: False)

    # Act
    result = runner.invoke(app, ["doctor"])

    # Assert: без диктора речи не будет, и doktor это признаёт (§5, §11)
    assert "Речь: диктор не найден" in result.stdout


def test_doctor_names_the_speech_channel(runner: CliRunner, app_config: Path) -> None:
    # Arrange: ``tts`` на журнальном канале — речь говорит сама и её видно (§5, ADR-0011)
    app_config.write_text(
        CONFIG + '\n[speech]\nsource = "tts"\nbackend = "log"\n', encoding="utf-8"
    )

    # Act
    result = runner.invoke(app, ["doctor"])

    # Assert: канал назван, а не помечен как непроверяемый
    assert "Речь: говорит Chernysh: журнал speech.log" in result.stdout
    assert "не проверяет" not in result.stdout


def test_doctor_fails_when_the_named_channel_is_absent(runner: CliRunner, app_config: Path) -> None:
    # Arrange: канал, которого в этой системе нет (§8: переопределение честное)
    app_config.write_text(
        CONFIG + '\n[speech]\nsource = "tts"\nbackend = "speechd"\n', encoding="utf-8"
    )

    # Act
    result = runner.invoke(app, ["doctor"])

    # Assert
    assert "нет доступного канала речи" in result.stdout
    assert "Traceback" not in result.stdout


def test_doctor_reports_history_contents(runner: CliRunner, app_config: Path) -> None:
    # Arrange
    with Sessions(data_db_path()) as store:
        store.append("s1", "user", "Привет")

    # Act
    result = runner.invoke(app, ["doctor"])

    # Assert: состояние sqlite названо числами (§5)
    assert "История:" in result.stdout
    assert "сообщений 1" in result.stdout


def test_doctor_reports_broken_history_without_traceback(
    runner: CliRunner, app_config: Path
) -> None:
    # Arrange: файл истории испорчен
    path = data_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"ne database")

    # Act
    result = runner.invoke(app, ["doctor"])

    # Assert: честная строка и ненулевой код, без трейсбека (§5, §17.6)
    assert "История:" in result.stdout
    assert "не читается" in result.stdout
    assert result.exit_code == 1
    assert "Traceback" not in result.stdout


def test_chat_probes_through_the_history_file(app_config: Path, tmp_path: Path) -> None:
    """§4.4: кэш пробы живёт в базе истории, а не в памяти процесса."""
    # Arrange
    from chernysh.core.capabilities import SettingCache
    from chernysh.frontends.cli import Chat

    # Act
    chat = Chat.create(
        None,
        sessions=Sessions(tmp_path / "history.db"),
        speech=False,
        history=tmp_path / "history",
    )

    # Assert: реестр получает кэш поверх того же ``Sessions``, что и диалог
    assert isinstance(chat.agent.registry.cache, SettingCache)
    chat.close()


def test_config_show_never_prints_secret(
    runner: CliRunner, app_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    app_config.write_text(
        CONFIG.replace('model = "qwen2.5:14b"', 'model = "qwen2.5:14b"\napi_key = "sk-leave-me"'),
        encoding="utf-8",
    )
    monkeypatch.setattr("chernysh.config._keyring_backend", lambda: None)

    # Act
    result = runner.invoke(app, ["config", "show"])

    # Assert (инвариант §1.2.5)
    assert result.exit_code == 0
    assert "sk-leave-me" not in result.stdout


def test_config_init_writes_template(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    target = tmp_path / "fresh" / "config.toml"
    monkeypatch.setenv("CHERNYSH_CONFIG", str(target))

    # Act
    result = runner.invoke(app, ["config", "init"])

    # Assert
    assert result.exit_code == 0
    assert target.is_file()
    assert "[providers.local]" in target.read_text(encoding="utf-8")


def test_chat_runs_and_later_phases_stay_honest(
    runner: CliRunner, app_config: Path, tmp_path: Path
) -> None:
    # Act: chat молчит (--speech off) и сразу ловит EOF
    live = runner.invoke(app, ["chat", "--speech", "off"], input="")

    # Assert: Ф1 работает, Ф4 честно называет свою фазу (ТЗ §16)
    assert live.exit_code == 0
    assert "local" in live.stdout and "/help" in live.stdout
    tui = runner.invoke(app, ["tui"])
    assert tui.exit_code == 64
    assert "фаза" in tui.stdout
    # путь платформенный: Windows — LOCALAPPDATA, Linux — XDG_DATA_HOME (§5)
    assert data_db_path().is_file()


def test_version_option_matches_the_command(runner: CliRunner) -> None:
    """§14 пишет дымовую проверку как `--version` — раньше такого варианта не было."""
    # Act
    flag = runner.invoke(app, ["--version"])
    command = runner.invoke(app, ["version"])

    # Assert: оба пути дают версию и нулевой код
    assert flag.exit_code == 0 and flag.stdout.strip() == __version__
    assert command.exit_code == 0 and command.stdout.strip() == __version__


def test_web_command_is_no_longer_a_phase_stub(runner: CliRunner) -> None:
    """Ф3 началась: `web` больше не «придёт позже» — но и сервер не поднимает.

    Проверка идёт по `--help`: реальный запуск слушал бы порт, и тест вис
    (`tests/test_web_server.py` проверяет маршруты через ASGI-транспорт).
    """
    # Act
    result = runner.invoke(app, ["web", "--help"])

    # Assert: команда живая, флаги §10/§15 на месте
    assert result.exit_code == 0
    assert "--port" in result.stdout and "--open" in result.stdout
    assert "фаза" not in result.stdout


def test_ask_reads_prompt_from_stdin(
    runner: CliRunner, app_config: Path, local_server: ScriptedServer
) -> None:
    # Act
    result = runner.invoke(app, ["ask"], input="Привет из пайпа\n")

    # Assert
    assert result.exit_code == 0
    body = local_server.json_bodies[-1]["messages"]
    assert body[-1] == {"role": "user", "content": "Привет из пайпа"}


def test_ctrl_c_stops_ask_and_keeps_partial_answer(
    runner: CliRunner, app_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: сервер отдаёт одно предложение и обрывается по KeyboardInterrupt (§6.1)
    monkeypatch.setattr(
        ProviderRegistry, "_build", lambda self, name, profile: InterruptedProvider()
    )

    # Act
    result = runner.invoke(app, ["ask", "Привет"])

    # Assert: код отмены и golden-фраза; черновик не потерян — он в истории (§6.3)
    assert result.exit_code == 130
    assert "Остановлено" in result.stdout
    with Sessions(data_db_path()) as store:
        draft = store.last(store.dialogs()[0].id, role="assistant")
    assert draft is not None and draft.cancelled
    assert draft.content.startswith("Привет")


class InterruptedProvider:
    """Провайдер, который прерывается на середине ответа."""

    kind = "openai"
    name = "interrupted"

    async def capabilities(self) -> object:
        from chernysh.core.provider import Capabilities

        return Capabilities(stream=True)

    async def models(self) -> list[str]:
        return ["m"]

    async def count_tokens(self, messages: object) -> int | None:
        del messages
        return None

    async def chat(self, req: object) -> object:
        from chernysh.core.provider import Delta

        yield Delta(text="Привет.")
        raise KeyboardInterrupt

    async def aclose(self) -> None:
        return None


def test_chat_speech_backend_log_writes_speech_log(
    runner: CliRunner, app_config: Path, local_server: ScriptedServer
) -> None:
    # Arrange
    from chernysh.config import speech_log_path

    # Act: канал назван флагом — значит чат говорит сам, а не отдаёт чтение экрану
    result = runner.invoke(app, ["chat", "--speech-backend", "log"], input="Привет\n")

    # Assert: П-1 шаг 2 — ответ и на экране, и в журнале речи одними словами
    assert result.exit_code == 0
    assert "Привет." in result.stdout
    spoken = speech_log_path().read_text(encoding="utf-8").splitlines()
    assert any("Привет." in line for line in spoken)
    assert not any("secret" in line.lower() for line in spoken)


def test_unknown_speech_backend_leaves_chat_working(
    runner: CliRunner, app_config: Path, local_server: ScriptedServer
) -> None:
    from chernysh.config import speech_log_path

    # Act: канала с таким именем нет — чат обязан остаться живым (§17.6)
    result = runner.invoke(app, ["chat", "--speech-backend", "flute"], input="Привет\n")

    # Assert: ответ напечатан, речь просто отсутствует, без трейсбека
    assert result.exit_code == 0
    assert "Привет." in result.stdout
    assert "Traceback" not in result.stdout
    assert not speech_log_path().exists()


def test_speech_off_beats_named_backend(runner: CliRunner, app_config: Path) -> None:
    from chernysh.config import speech_log_path

    # Act: явное «молчать» сильнее имени канала
    result = runner.invoke(app, ["chat", "--speech", "off", "--speech-backend", "log"], input="")

    # Assert
    assert result.exit_code == 0
    assert not speech_log_path().exists()


def test_config_init_creates_a_file_once(runner: CliRunner, app_config: Path) -> None:
    """П‑1 1: конфиг создаётся одной командой и не затирается молча (§5)."""
    # Arrange
    app_config.unlink()

    # Act
    first = runner.invoke(app, ["config", "init"])
    second = runner.invoke(app, ["config", "init"])

    # Assert
    assert first.exit_code == 0
    assert app_config.exists()
    assert "ok" in first.stdout
    assert "exists" in second.stdout
    assert "[provider]" in app_config.read_text(encoding="utf-8")


def test_set_key_reads_the_secret_without_echo(runner: CliRunner, app_config: Path) -> None:
    """П‑1 1: ключ вводится без эха и не попадает ни в вывод, ни в конфиг (§5)."""

    # Arrange: getpass и keyring подменены, `input` запрещён
    prompts: list[str] = []

    def fake_getpass(prompt: str = "") -> str:
        prompts.append(prompt)
        return SECRET

    def no_input(*args: object, **kwargs: object) -> str:
        raise AssertionError("секрет нельзя читать через input(): он остаётся в эхо и в истории")

    saved: list[tuple[str, str]] = []
    monkey = pytest.MonkeyPatch()
    monkey.setattr("chernysh.__main__.getpass.getpass", fake_getpass)
    monkey.setattr(
        "chernysh.__main__.set_secret", lambda name, value: saved.append((name, value)) or True
    )
    monkey.setattr("builtins.input", no_input)
    try:
        # Act
        result = runner.invoke(app, ["config", "set-key"])
    finally:
        monkey.undo()

    # Assert
    assert result.exit_code == 0
    assert prompts == [translator("ru").t("secret.prompt")]
    assert saved == [("local", SECRET)]
    assert SECRET not in result.stdout


def test_set_key_reports_a_broken_keyring(runner: CliRunner, app_config: Path) -> None:
    """Секрет не теряется молча: отказ хранилища — отдельная строка (§5)."""
    # Arrange
    monkey = pytest.MonkeyPatch()
    monkey.setattr("chernysh.__main__.getpass.getpass", lambda prompt="": SECRET)
    monkey.setattr("chernysh.__main__.set_secret", lambda name, value: False)
    try:
        # Act
        failed = runner.invoke(app, ["config", "set-key"])
    finally:
        monkey.undo()

    # Assert
    assert failed.exit_code == EXIT_FAIL
    assert SECRET not in failed.stdout
    assert translator("ru").t("secret.not_saved") in failed.stdout


def test_no_color_strips_ansi_before_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    """§5: `NO_COLOR` уважается — скринридеру цвет только мешает (§11)."""
    # Arrange
    monkeypatch.setenv("NO_COLOR", "1")

    # Act / Assert
    assert plain("[31mГотово[0m") == "Готово"


def test_color_survives_without_no_color(monkeypatch: pytest.MonkeyPatch) -> None:
    """Без `NO_COLOR` чужую раскраску не трогаем: пользователь её и хотел."""
    # Arrange
    monkeypatch.delenv("NO_COLOR", raising=False)

    # Act / Assert
    assert plain("[31mГотово[0m") == "[31mГотово[0m"


@pytest.mark.parametrize("raw", ["0", "false", "no", "off", "", " 0 "])
def test_force_color_off_is_not_a_permission_to_paint(
    raw: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§11: `rich` видит сам факт переменной как «красить»; конвенция — обратное."""
    # Arrange
    monkeypatch.setenv("FORCE_COLOR", raw)

    # Act
    quiet_color_env()

    # Assert
    assert "FORCE_COLOR" not in os.environ


def test_force_color_on_survives(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setenv("FORCE_COLOR", "1")

    # Act
    quiet_color_env()

    # Assert: «красить» просили сами — не мешаем
    assert os.environ.get("FORCE_COLOR") == "1"


def test_help_under_force_color_zero_lists_every_flag(tmp_path: Path) -> None:
    """Справка `chat --help` с `FORCE_COLOR=0`: без ANSI и без вырезанных опций.

    Раскрашенная таблица в 80 колонок не вмещает `--sandbox`, и скринридер читал
    бы список флагов не полный (§11). Переменная стоит в CI чаще, чем кажется.
    """
    # Arrange
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "FORCE_COLOR": "0", "COLUMNS": "80", "CHERNYSH_CONFIG": str(tmp_path)}

    # Act
    result = subprocess.run(
        [sys.executable, "-m", "chernysh", "chat", "--help"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )

    # Assert
    assert "\x1b[" not in result.stdout, result.stdout[:200]
    for flag in ("--sandbox", "--tools", "--approve", "--speech"):
        assert flag in result.stdout, flag


def test_chat_refuses_a_sandbox_that_is_not_there(
    runner: CliRunner, app_config: Path, tmp_path: Path
) -> None:
    # Arrange: опечатка в --sandbox не должна создавать файлы в неизвестном месте
    missing = tmp_path / "нет-такой-папки"

    # Act
    result = runner.invoke(app, ["chat", "--sandbox", str(missing)])

    # Assert: честная ошибка до сборки чата
    assert result.exit_code == EXIT_FAIL
    assert translator("ru").t("cli.no_sandbox", path=str(missing)) in result.stdout


def test_chat_accepts_an_existing_sandbox_flag_in_help(runner: CliRunner) -> None:
    # Act
    result = runner.invoke(app, ["chat", "--help"])

    # Assert: --tools, --sandbox, --approve видны в справке (ТЗ §7, §5)
    assert "--sandbox" in result.stdout
    assert "--approve" in result.stdout
    assert "--tools" in result.stdout


def test_chat_rejects_an_unknown_approve_mode(runner: CliRunner, app_config: Path) -> None:
    # Act
    result = runner.invoke(app, ["chat", "--approve", "иногда"])

    # Assert
    assert result.exit_code == EXIT_FAIL
    assert translator("ru").t("cli.need_approve", value="иногда") in result.stdout


def test_ask_stays_tool_free_by_default(runner: CliRunner, app_config: Path) -> None:
    # Arrange: в одноразовом запросе подтверждать некому — инструменты выключены
    monkeyprompt = "echo"

    # Act
    result = runner.invoke(app, ["ask", "--help"])

    # Assert
    assert monkeyprompt not in result.stdout
    assert "--tools" in result.stdout


def test_history_file_creates_its_directory(tmp_path: Path) -> None:
    """§11: каталог `state/` не создавался — `prompt_toolkit` падал на `Enter`.

    Падение было внутри потока событий («Press ENTER to continue…»), то есть для
    пользователя со скринридером это тупик: строка введена, ответа нет.
    """
    # Arrange
    target = tmp_path / "state" / "history"

    # Act
    made = file_history(target)
    made.store_string("тут?")

    # Assert
    assert target.parent.is_dir()
    assert "тут?" in target.read_text(encoding="utf-8")


def test_history_write_failure_leaves_the_chat_alive(tmp_path: Path) -> None:
    """Нет прав на запись в историю — стрелка вверх пропадает, чат живёт (§17.3)."""
    # Arrange
    made = file_history(tmp_path / "state" / "history")
    shutil.rmtree(tmp_path / "state")

    # Act / Assert: без исключения
    made.store_string("тихо")


def test_reader_without_a_terminal_is_plain_input(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange: пайп и тесты не должны получать перерисовку строки ввода (§11)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)

    # Act / Assert
    assert make_reader(Path("нет-такого-файла")) is input


def test_doctor_balance_failure_does_not_claim_a_tariff_problem() -> None:
    """403 на `/balance` при живом токене — недоступность эндпоинта, не доступ (§5).

    Замер 2026-12-04: `/balance` отвечает 403 от nginx с HTML-телом, при этом
    `/v1/models` и чат дают 200, а `X-Client-Id`/`X-Session-Id` ничего не меняют.
    Общая фраза про тариф уводила бы пользователя проверять доступ, которого ему
    и так дают (ADR-0025).
    """

    class _Client:
        async def access_token(self, *, force: bool = False) -> str:
            return "токен"

        def token_ttl(self) -> float:
            return 1800.0

        async def balance(self) -> int:
            raise ProviderError("auth", i18n_key="error.forbidden.spoken", status=403)

    # Act
    rows = run(
        _auth_rows(
            _Client(), ProviderProfile(kind="gigachat", model="GigaChat-2"), translator("ru")
        )
    )
    balance = [row for row in rows if row.label == translator("ru").t("doctor.balance")]

    # Assert
    assert balance and not balance[0].ok
    assert "не отдаётся на этом тарифе" in balance[0].value
    assert "Проверьте тариф" not in balance[0].value
