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
    from collections.abc import Callable

#: имя библиотеки из установочного каталога NVDA (ищется в PATH и реестре)
DLL_NAME = "nvdaControllerClient64.dll"

#: код успешного ответа NVDA Controller Client
OK = 0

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
    """Найти DLL по ключу реестра установки NVDA (ТЗ §8: путь неизвестен заранее)."""
    try:
        import winreg
    except ImportError as err:  # Linux: реестра нет — тот же ответ «канала нет» (§17.8)
        raise OSError("реестр Windows недоступен на этой системе") from err

    key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\NVDA"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, key_path) as key:
                folder = str(winreg.QueryValueEx(key, "DisplayIcon")[0])
        except OSError:  # noqa: S112 - следующая ветка реестра, не ошибка
            continue
        parent = folder.rsplit("\\", 1)[0] if "\\" in folder else ""
        if parent and _WIN_DLL is not None:
            return _WIN_DLL(f"{parent}\\{DLL_NAME}")
    raise OSError(f"{DLL_NAME} не найден")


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


__all__ = ["DLL_NAME", "NvdaBackend"]
