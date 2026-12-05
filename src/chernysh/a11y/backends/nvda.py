"""NVDA — канал экранного диктора Windows (ТЗ §8).

``nvdaControllerClient64.dll`` грузится лениво и один раз: импорт модуля обязан
оставаться безвредным там, где NVDA нет (CI, Linux, машина без диктора).
Дальше три функции: ``nvdaController_testIfRunning`` (0 — диктор живёт),
``nvdaController_speakText`` и ``nvdaController_cancelSpeech``.

Речь идёт именно через NVDA, а не через SAPI: тогда реплики попадают в тот же
канал, что и остальной экран, и пользователь слышит их в общей очерёдности
диктора. ``loader`` подменяется в тестах — на них же держится
проверка «нет DLL → бэкенд недоступен, а не падает».
"""

from __future__ import annotations

import ctypes
from typing import TYPE_CHECKING, Any

from .base import BackendUnavailable

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

#: имя библиотеки из установочного каталога NVDA (ищется в PATH и реестре)
DLL_NAME = "nvdaControllerClient64.dll"

#: код успешного ответа NVDA Controller Client
OK = 0

#: процесс диктора: по нему NVDA узнаётся и без клиентской DLL (§11, ADR-0018)
PROCESS = "nvda.exe"

#: ключ реестра установки NVDA
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\NVDA"

#: WinDLL существует только на Windows — ищем через getattr: импорт модуля
#: обязан оставаться безвредным на Linux и в CI (§17.8)
_WIN_DLL = getattr(ctypes, "WinDLL", None)


def _load(name: str) -> Any:
    """Загрузить клиент NVDA: из PATH, затем из каталога установки по реестру."""
    if _WIN_DLL is None:
        raise OSError(f"{name}: WinDLL доступен только на Windows")
    try:
        return _WIN_DLL(name)
    except OSError:
        return _load_from_registry()


def _load_from_registry() -> Any:
    """Найти DLL в каталоге установки NVDA (ТЗ §8: путь неизвестен заранее).

    Сначала `InstallDir`: в NVDA 2026.1.1 библиотека лежит в корне установки, а
    `DisplayIcon` указывает в `images\\nvda.ico` — один шаг вверх от него давал
    несуществующий путь, и диктор считался отсутствующим (ADR-0018).
    """
    try:
        import winreg
    except ImportError as err:  # Linux: реестра нет — тот же ответ «канала нет» (§17.8)
        raise OSError("реестр Windows недоступен на этой системе") from err

    if _WIN_DLL is None:
        raise OSError(f"{DLL_NAME}: WinDLL доступен только на Windows")
    tried: list[str] = []
    hives = [getattr(winreg, name) for name in ("HKEY_LOCAL_MACHINE", "HKEY_CURRENT_USER")]
    for hive in hives:
        for folder in _install_folders(winreg, hive):
            candidate = f"{folder}\\{DLL_NAME}"
            tried.append(candidate)
            try:
                return _WIN_DLL(candidate)
            except OSError:  # noqa: S112 - следующий кандидат, финальный отказ ниже
                continue
    detail = ", ".join(tried) or "ключа установки NVDA в реестре нет"
    raise OSError(f"{DLL_NAME} не найдена: {detail}")


def _install_folders(winreg: Any, hive: Any) -> list[str]:
    """Каталоги-кандидаты: `InstallDir` первым, `DisplayIcon` — запасной.

    Порядок важен: `DisplayIcon` в 2026.1.1 ведёт в подпапку `images`, поэтому от
    него поднимаемся вверх по всем уровням, пока не дойдём до корня установки.
    """
    try:
        with winreg.OpenKey(hive, UNINSTALL_KEY) as key:
            values = {name: str(value) for name, value, _ in _values(winreg, key)}
    except OSError:
        return []
    out: list[str] = []
    install = values.get("InstallDir", "").strip('"').rstrip("\\")
    if install:
        out.append(install)
    icon = values.get("DisplayIcon", "").strip('"')
    for parent in _parents(icon):
        if parent and parent not in out:
            out.append(parent)
    return out


def _values(winreg: Any, key: Any) -> Iterable[tuple[str, Any, int]]:
    """Значения ключа реестра; недоступный ключ — пустой список, не ошибка."""
    try:
        count = int(winreg.QueryInfoKey(key)[1])
    except (OSError, TypeError, IndexError):
        return ()
    return (winreg.EnumValue(key, i) for i in range(count))


def _parents(path: str) -> list[str]:
    """Каталоги от пути вверх: `C:\\NVDA\\images\\nvda.ico` даёт `images` и `NVDA`."""
    stem = path.rsplit(".", 1)[0] if "." in path else path
    out: list[str] = []
    current = stem.rsplit("\\", 1)[0] if "\\" in stem else ""
    while current:
        out.append(current)
        if "\\" not in current:
            break
        current = current.rsplit("\\", 1)[0]
    return out


def running(probe: Callable[[], Iterable[str]] | None = None) -> bool:
    """Запущен ли NVDA как процесс (§11, ADR-0018).

    Клиентская библиотека для этого не нужна: диктор читает терминал сам, и
    именно поэтому Chernysh при нём молчит. `probe` подменяет список процессов в
    тестах, чтобы проверка не зависела от машины (§14).
    """
    names = probe() if probe is not None else _process_names()
    return any(str(name).lower() == PROCESS for name in names)


def installed() -> bool:
    """Есть ли клиентская библиотека: без неё канал `speakText` недоступен."""
    try:
        client = _load(DLL_NAME)
    except (OSError, ValueError):
        return False
    return getattr(client, "nvdaController_speakText", None) is not None


class _ProcessEntry32W(ctypes.Structure):
    """`PROCESSENTRY32W` из `tlhelp32.h` — имена процессов без новой зависимости (§17.2)."""

    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


#: TH32CS_SNAPPROCESS
_SNAP_PROCESS = 0x00000002


def _process_names() -> list[str]:
    """Имена процессов через Toolhelp32; не Windows и отказы — пустой список."""
    kernel32 = getattr(getattr(ctypes, "windll", None), "kernel32", None)
    if kernel32 is None:  # POSIX: WinDLL нет, процессов не видим (§17.8)
        return []
    snapshot = kernel32.CreateToolhelp32Snapshot(_SNAP_PROCESS, 0)
    if snapshot in (-1, 0, None):
        return []
    entry = _ProcessEntry32W()
    entry.dwSize = ctypes.sizeof(_ProcessEntry32W)
    names: list[str] = []
    try:
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return names
        while True:
            names.append(str(entry.szExeFile))
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                return names
    except OSError:  # список процессов не должен ронять пробку диктора (§17.3)
        return names
    finally:
        kernel32.CloseHandle(snapshot)


class NvdaBackend:
    """Говорит через NVDA, если диктор запущен на этой машине."""

    name = "nvda"
    journal = False

    def __init__(self, loader: Callable[[str], Any] | None = None) -> None:
        self._loader = loader or _load
        self._client: Any | None = None
        self._probed = False
        self._ok = False

    def available(self) -> bool:
        """Проверить диктор один раз; повторная проверка — после :meth:`close`."""
        if not self._probed:
            self._probed = True
            self._ok = self._probe()
        return self._ok

    def speak(self, text: str, *, interrupt: bool = False) -> None:
        if interrupt:
            self.cancel()
        self._call("nvdaController_speakText", text)

    def cancel(self) -> None:
        if self._ok:
            self._call("nvdaController_cancelSpeech")

    def close(self) -> None:
        """Забыть пробку: при следующем запуска проверим диктор заново."""
        self._client = None
        self._probed = False
        self._ok = False

    def _probe(self) -> bool:
        try:
            client = self._loader(DLL_NAME)
            alive = int(client.nvdaController_testIfRunning())
        except (OSError, ValueError, AttributeError):
            return False
        if alive != OK:
            return False
        self._client = client
        return True

    def _call(self, function: str, *args: object) -> None:
        if self._client is None:
            raise BackendUnavailable("NVDA не запущен")
        try:
            code = int(getattr(self._client, function)(*args))
        except (OSError, AttributeError) as err:
            self._ok = self._probed = False
            raise BackendUnavailable(f"NVDA: {function} — {err}") from err
        if code != OK:
            raise BackendUnavailable(f"NVDA: {function} вернул код {code}")


__all__ = ["DLL_NAME", "PROCESS", "NvdaBackend", "installed", "running"]
