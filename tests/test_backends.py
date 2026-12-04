"""Бэкенды речи: ленивость, отказ «недоступен», флаги каналов (ТЗ §8, §17.8).

Системных зависимостей в прогоне нет: NVDA приходит подменённым `loader`,
SAPI — подменённым `factory`, speechd — подставной «библиотекой». Проверка
«нет канала → бэкенд недоступен, а не падает» важна ровно потому, что на
машине без диктора и в CI приложение обязано оставаться рабочим.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from chernysh.a11y import announce
from chernysh.a11y.backends import (
    Backend,
    BackendUnavailable,
    LogBackend,
    NvdaBackend,
    PlayerBackend,
    SapiBackend,
    SpeechdBackend,
)
from chernysh.a11y.backends import nvda as nvda_mod
from chernysh.a11y.backends import speechd as speechd_mod
from chernysh.a11y.backends.base import PANE_KEYS, SOURCE_CYCLE
from chernysh.a11y.backends.sapi import ASYNC
from chernysh.config import APP_NAME


class Fn:
    """Вызываемый объект с атрибутами: ctypes вешает на функцию `restype`."""

    def __init__(self, impl: Callable[..., Any] | None = None, result: Any = 0) -> None:
        self.impl = impl
        self.result = result
        self.calls: list[tuple[Any, ...]] = []

    def __call__(self, *args: Any) -> Any:
        self.calls.append(args)
        return self.result if self.impl is None else self.impl(*args)


class FakeLib:
    """Минимум `libspeechd`: четыре функции и запись вызовов."""

    def __init__(
        self,
        *,
        conn: bytes | None = b"conn",
        open_error: int = 0,
        say: int = 0,
    ) -> None:
        self.spd_open = Fn(impl=_open_error(open_error), result=conn)
        self.spd_say = Fn(result=say)
        self.spd_cancel = Fn(result=0)
        self.spd_close = Fn(result=0)


def _open_error(value: int) -> Callable[..., Any] | None:
    if value == 0:
        return None

    def _fail(*args: Any) -> bytes | None:
        args[2].value = value  # ctypes.c_int из byref — код ошибки демона
        return None

    return _fail


class FakeVoice:
    """Минимум `ISpeechVoice`:Speak с флагами и поле скорости (`Rate`, как в COM)."""

    def __init__(self, *, raises: bool = False) -> None:
        self.spoken: list[tuple[str, int]] = []
        self.Rate = 0
        self.raises = raises

    def Speak(self, text: str, flags: int = 0) -> None:
        if self.raises:
            raise OSError(-2147221005)  # HRESULT: класс не зарегистрирован
        self.spoken.append((text, flags))


# --- контракт §8 -------------------------------------------------------------


@pytest.mark.parametrize(
    "backend",
    [
        LogBackend(Path("speech.log")),
        NvdaBackend(loader=lambda name: None),
        SapiBackend(factory=lambda: None),
        SpeechdBackend(library=None),
        PlayerBackend(),
    ],
)
def test_backends_fit_the_protocol(backend: Backend) -> None:
    # Assert: любой канал речи отдаёт очередь тот же интерфейс (§2)
    assert isinstance(backend, Backend)
    assert backend.name


def test_unavailable_backends_do_not_crash_the_app() -> None:
    # Act / Assert: «канала нет» — это `available() is False`, не исключение
    assert not NvdaBackend(loader=_raise_oserror).available()
    assert not SapiBackend(factory=_raise_import).available()
    assert not SpeechdBackend(library=None).available()
    assert not PlayerBackend().available()


def _raise_oserror(name: str) -> Any:
    raise OSError(f"{name} не найден")


def _raise_import() -> Any:
    raise ImportError("no module named comtypes")


# --- журнал (§8, §13 П-1) ----------------------------------------------------


def test_log_records_what_was_spoken(tmp_path: Path) -> None:
    # Arrange
    log = LogBackend(tmp_path / "speech.log")

    # Act
    log.speak("Первая.")
    log.speak("Вторая.", interrupt=True)
    log.cancel()

    # Assert: формат «время флаг текст» — по нему приёмка сверяет golden-строки
    lines = log.lines()
    assert len(lines) == 3
    assert lines[0].endswith(" Первая.") and " ! " not in lines[0]
    assert lines[1].endswith(" ! Вторая.")
    assert lines[2].endswith(" -")
    assert all(line[10] == "T" and line.split(" ")[0].endswith("Z") for line in lines)


def test_log_without_file_reads_empty(tmp_path: Path) -> None:
    # Act / Assert
    assert LogBackend(tmp_path / "missing.log").lines() == []


def test_log_default_path_lives_in_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: каталог данных задаётся переменной своей ОС (ТЗ §5)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))

    # Act
    log = LogBackend()

    # Assert: файл лежит в каталоге данных, а не рядом с репозиторием (§5)
    assert log.path == tmp_path / APP_NAME / "speech.log"


def test_log_creates_missing_folder(tmp_path: Path) -> None:
    # Arrange
    log = LogBackend(tmp_path / "deep" / "nested" / "speech.log")

    # Act
    log.speak("Есть.")

    # Assert
    assert log.path.exists() and log.lines()


# --- NVDA (§8 строка `nvda`) -------------------------------------------------


def test_nvda_needs_a_running_controller() -> None:
    # Arrange: DLL есть, диктор не отвечает нулём
    client = type("C", (), {"nvdaController_testIfRunning": lambda self: 1})()

    # Act / Assert
    assert not NvdaBackend(loader=lambda name: client).available()


def test_nvda_speaks_and_cancels_through_client() -> None:
    # Arrange
    client = FakeClient()
    backend = NvdaBackend(loader=lambda name: client)

    # Act
    assert backend.available()
    backend.speak("Привет.")
    backend.speak("Срочно.", interrupt=True)
    backend.cancel()

    # Assert: текст уходит как есть, barge-in — через cancelSpeech
    assert client.said == ["Привет.", "Срочно."]
    assert client.cancels == 2


def test_nvda_error_code_is_backend_unavailable() -> None:
    # Arrange: клиент жив, но speakText вернул код ошибки
    client = FakeClient(speak_code=5)
    backend = NvdaBackend(loader=lambda name: client)
    assert backend.available()

    # Act / Assert
    with pytest.raises(BackendUnavailable):
        backend.speak("Не произнесено.")


def test_nvda_close_forgets_the_probe() -> None:
    # Arrange: считаем обращения к DLL
    calls: list[str] = []

    def loader(name: str) -> Any:
        calls.append(name)
        return FakeClient()

    backend = NvdaBackend(loader=loader)
    assert backend.available()
    assert backend.available() and len(calls) == 1  # диктор проверяется один раз

    # Act
    backend.close()

    # Assert: состояние забыто — проверка повторяется
    assert backend.available() and len(calls) == 2


def test_nvda_without_loaders_is_unavailable_and_load_from_registry_raises() -> None:
    # Assert: путь из реестра тоже не находим — OSError, а не молчаливый None
    assert not NvdaBackend().available()
    with pytest.raises(OSError):
        nvda_mod._load_from_registry()


def test_nvda_dll_name_matches_the_installer() -> None:
    # Assert: имя библиотеки диктора — из установщика NVDA, 64-бит
    assert nvda_mod.DLL_NAME == "nvdaControllerClient64.dll"


def test_nvda_process_name_is_the_launcher() -> None:
    # Assert: по этому имени ищем диктор в списке процессов (§11, ADR-0018)
    assert nvda_mod.PROCESS == "nvda.exe"


@pytest.mark.parametrize(
    ("names", "found"),
    [
        (["nvda.exe", "python.exe"], True),
        (["NVDA.EXE"], True),
        (["nvidiaOverlay.exe"], False),
        ([], False),
    ],
    ids=["running", "case-insensitive", "similar-name", "absent"],
)
def test_running_looks_at_the_process_not_at_the_library(names: list[str], found: bool) -> None:
    # Act / Assert: `probe` подменяет список процессов (§14)
    assert nvda_mod.running(lambda: names) is found


def test_running_without_windows_says_no() -> None:
    # Act / Assert: нет Toolhelp32 — «не видим», а не падение (§17.8)
    assert nvda_mod.running() in (True, False)


class _FakeKey:
    """Ключ реестра-заглушка: настоящий `winreg` поддерживает `with`."""

    def __enter__(self) -> str:
        return "NVDA"

    def __exit__(self, *exc: object) -> bool:
        return False


class FakeWinreg:
    """Минимум `winreg` для проверки поиска каталога NVDA (замер 2026-12-04)."""

    HKEY_LOCAL_MACHINE = "HKLM"
    HKEY_CURRENT_USER = "HKCU"

    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def OpenKey(self, hive: str, name: str) -> _FakeKey:
        if not self.values:
            raise OSError(2, "нет такого ключа")
        return _FakeKey()

    def QueryInfoKey(self, key: str) -> tuple[int, int, int]:
        return (0, len(self.values), 0)

    def EnumValue(self, key: str, index: int) -> tuple[str, str, int]:
        name = list(self.values)[index]
        return (name, self.values[name], 1)


def test_install_folder_prefers_install_dir_over_display_icon() -> None:
    """Замер NVDA 2026-1.1: `DisplayIcon` ведёт в `images\\nvda.ico` (ADR-0018).

    Один шаг вверх от него давал `C:\\Program Files\\NVDA\\images`, где
    библиотеки нет, — и диктор считался ненайденным.
    """
    # Arrange
    reg = FakeWinreg(
        {
            "DisplayName": "NVDA 2026.1.1",
            "DisplayIcon": r"C:\Program Files\NVDA\images\nvda.ico",
            "InstallDir": r"C:\Program Files\NVDA",
        }
    )

    # Act
    folders = nvda_mod._install_folders(reg, reg.HKEY_LOCAL_MACHINE)

    # Assert: сначала корень установки, потом остальные уровни от иконки
    assert folders[0] == r"C:\Program Files\NVDA"
    assert r"C:\Program Files\NVDA\images" in folders


def test_install_folder_without_registry_keys_is_empty() -> None:
    # Arrange
    reg = FakeWinreg({})

    # Act / Assert
    assert nvda_mod._install_folders(reg, reg.HKEY_LOCAL_MACHINE) == []


def test_parents_walks_up_to_the_root() -> None:
    # Act
    parents = nvda_mod._parents(r"C:\Program Files\NVDA\images\nvda.ico")

    # Assert: файлы над каталогом, «точка в имени каталогом» — не ошибка пути
    assert parents[:2] == [r"C:\Program Files\NVDA\images", r"C:\Program Files\NVDA"]


def test_installed_follows_the_loader(monkeypatch: pytest.MonkeyPatch) -> None:
    """`installed` — только про библиотеку; запущен ли диктор, решает `running`."""
    # Arrange: библиотека есть и умеет speakText
    monkeypatch.setattr(nvda_mod, "_load", lambda name: FakeClient())

    # Act / Assert
    assert nvda_mod.installed() is True

    # Arrange: библиотеки нет
    def boom(name: str) -> object:
        raise FileNotFoundError(name)

    monkeypatch.setattr(nvda_mod, "_load", boom)

    # Act / Assert
    assert nvda_mod.installed() is False


class FakeClient:
    """Минимум `nvdaControllerClient64.dll` для тестов."""

    def __init__(self, *, speak_code: int = 0) -> None:
        self.said: list[str] = []
        self.cancels = 0
        self.speak_code = speak_code

    def nvdaController_testIfRunning(self) -> int:
        return 0

    def nvdaController_speakText(self, text: str) -> int:
        self.said.append(text)
        return self.speak_code

    def nvdaController_cancelSpeech(self) -> int:
        self.cancels += 1
        return 0


# --- SAPI5 (§8 строка `sapi`, extra `speech`) --------------------------------


def test_sapi_uses_async_and_purge_flags() -> None:
    # Arrange
    voice = FakeVoice()
    backend = SapiBackend(factory=lambda: voice)

    # Act
    assert backend.available()
    backend.speak("Обычная.")
    backend.speak("Срочная.", interrupt=True)

    # Assert: 1 — асинхронно (поток не встаёт), 3 — ещё и чистить очередь (§8)
    assert voice.spoken == [("Обычная.", 1), ("Срочная.", 3)]


def test_sapi_rate_is_clamped_and_applied() -> None:
    # Arrange: значение вне диапазона могло прийти из чужого конфига
    voice = FakeVoice()
    backend = SapiBackend(factory=lambda: voice, rate=500)

    # Act / Assert: компонент бросает на чужом значении — ограничиваем сами
    assert backend.rate == 100
    assert backend.available() and voice.Rate == 100
    backend.set_rate(-500)
    assert backend.rate == -100 and voice.Rate == -100


def test_sapi_speak_failure_resets_the_component() -> None:
    # Arrange: первый компонент жив до `Speak`, второй — исправный
    voices: list[FakeVoice] = []

    def factory() -> FakeVoice:
        voice = FakeVoice(raises=not voices)
        voices.append(voice)
        return voice

    backend = SapiBackend(factory=factory)
    assert backend.available()

    # Act / Assert: речь не состоялась — это «канал умер», а не молчание
    with pytest.raises(BackendUnavailable):
        backend.speak("Тишина.")
    assert voices[0].spoken == []

    # Assert: состояние сброшено, следующий проб поднимает живой компонент
    assert backend.available() and len(voices) == 2
    backend.speak("Слышно.")
    assert voices[1].spoken == [("Слышно.", ASYNC)]


def test_sapi_cancel_without_voice_is_quiet() -> None:
    # Arrange
    backend = SapiBackend(factory=_raise_import)

    # Act / Assert: отменять нечего — исключений быть не должно
    assert not backend.available()
    backend.cancel()


def test_sapi_speak_before_available_raises() -> None:
    # Arrange
    backend = SapiBackend(factory=lambda: FakeVoice())

    # Act / Assert: говорить можно только после проверки канала
    with pytest.raises(BackendUnavailable):
        backend.speak("Без проверки.")


# --- speechd (§8 строка `speechd`) -------------------------------------------


def test_speechd_opens_with_message_priority() -> None:
    # Arrange
    lib = FakeLib()
    backend = SpeechdBackend(library=lib)

    # Act
    assert backend.available()

    # Assert: имя клиента и канал — свои, приоритет MESSAGE (4) — обычный поток
    assert lib.spd_open.calls[0][0] == speechd_mod.CLIENT_NAME
    assert lib.spd_open.calls[0][-1] == speechd_mod.PRIORITY_MESSAGE


def test_speechd_says_with_important_priority_on_interrupt() -> None:
    # Arrange
    lib = FakeLib()
    backend = SpeechdBackend(library=lib)
    backend.available()

    # Act
    backend.speak("Обычная.")
    backend.speak("Срочная.", interrupt=True)

    # Assert: прерывание делает сам демон — сначала cancel, затем IMPORTANT (§8)
    assert [call[0] for call in lib.spd_say.calls] == [
        speechd_mod.PRIORITY_MESSAGE,
        speechd_mod.PRIORITY_IMPORTANT,
    ]
    assert lib.spd_cancel.calls
    assert lib.spd_say.calls[-1][1] == "Срочная.".encode()


def test_speechd_rejected_speech_is_unavailable() -> None:
    # Arrange: демон принял соединение, но отверг реплику
    backend = SpeechdBackend(library=FakeLib(say=1))
    backend.available()

    # Act / Assert
    with pytest.raises(BackendUnavailable):
        backend.speak("Не слышно.")


def test_speechd_open_error_means_unavailable() -> None:
    # Arrange: spd_open вернул NULL и код ошибки (демон не запущен)
    backend = SpeechdBackend(library=FakeLib(conn=None, open_error=1))

    # Act / Assert
    assert not backend.available()


def test_speechd_closes_only_its_own_connection() -> None:
    # Arrange: библиотека пришла извне — закрывает её хозяин
    lib = FakeLib()
    borrowed = SpeechdBackend(library=lib)
    borrowed.available()
    borrowed.close()
    assert not lib.spd_close.calls

    # Act / Assert: соединение поднято самим бэкендом — закрываем его
    owned_lib = FakeLib()
    owned = SpeechdBackend()
    owned._lib = owned_lib  # проверка внутреннего контракта `close`
    owned._opened = True
    owned.available()
    owned.close()
    assert owned_lib.spd_close.calls


def test_speechd_without_library_is_unavailable() -> None:
    # Arrange / Act / Assert: ни одного имени из LIB_NAMES не загрузилось
    assert speechd_mod._load(names=("нет-такой-библиотеки.so",)) is None
    assert not SpeechdBackend(library=None).available()


# --- плеер (§8 строка `player`, фаза Ф5) -------------------------------------


def test_player_is_a_placeholders_until_f5() -> None:
    # Assert: офлайн-синтез заявлен списком проб, но в v1 молчит
    backend = PlayerBackend()
    assert not backend.available()
    with pytest.raises(BackendUnavailable):
        backend.speak("Появится в Ф5.")
    backend.cancel()
    backend.close()


# --- источник озвучки (§9 `F7`) ---------------------------------------------


def test_f7_source_cycle_follows_the_spec() -> None:
    # Assert: обход и подписи — один источник для фронта и речи (§9)
    assert SOURCE_CYCLE == ("answer", "trace", "off")
    assert set(PANE_KEYS) == {"dialog", "trace", "answer"}


class _Channel:
    """Подставной диктор для :func:`screen_reader`: только ответ «я есть»."""

    journal = False

    def __init__(self, name: str, *, alive: bool, log: list[str]) -> None:
        self.name = name
        self._alive = alive
        self._log = log

    def available(self) -> bool:
        self._log.append(f"probe:{self.name}")
        return self._alive

    def close(self) -> None:
        self._log.append(f"close:{self.name}")


def _patch_readers(
    monkeypatch: pytest.MonkeyPatch, *, nvda: bool, speechd: bool, process: bool = False
) -> list[str]:
    """Подменить оба дикторских канала и пробу процесса; вернуть журнал вызовов."""
    log: list[str] = []
    monkeypatch.setattr(announce, "NvdaBackend", lambda: _Channel("nvda", alive=nvda, log=log))
    monkeypatch.setattr(
        announce, "SpeechdBackend", lambda: _Channel("speechd", alive=speechd, log=log)
    )
    monkeypatch.setattr(announce, "nvda_running", lambda: process)
    return log


def test_screen_reader_reports_the_channel_that_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange: NVDA молчит, speechd отвечает (§8: NVDA → SAPI → speechd)
    log = _patch_readers(monkeypatch, nvda=False, speechd=True)

    # Act / Assert
    assert announce.screen_reader() == "speechd"
    assert log == ["probe:nvda", "close:nvda", "probe:speechd", "close:speechd"]


def test_screen_reader_is_empty_when_nothing_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    _patch_readers(monkeypatch, nvda=False, speechd=False)

    # Act / Assert: «не обнаружен» — это пустая строка, а не исключение
    assert announce.screen_reader() == ""


def test_screen_reader_closes_what_it_probed(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange: проба `doctor` не оставляет висящего соединения с диктором
    log = _patch_readers(monkeypatch, nvda=True, speechd=False)

    # Act
    assert announce.screen_reader() == "nvda"

    # Assert: первый ответ победил, второй канал не тронут
    assert log == ["probe:nvda", "close:nvda"]


def test_screen_reader_believes_the_process_without_a_client_library(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-0018: `nvdaControllerClient64.dll` не ставится вместе с NVDA.

    Без неё канал `speakText` мертв, но диктор читает терминал — а это ровно то,
    ради чего §11 просит Chernysh молчать. Значит, «скринридер обнаружен» должно
    звучать и по процессу.
    """
    # Arrange
    _patch_readers(monkeypatch, nvda=False, speechd=False, process=True)

    # Act / Assert
    assert announce.screen_reader() == "nvda"
