"""Реестр профилей и активного провайдера (ТЗ §4, §5).

Здесь — единственное место, где ``kind`` профиля превращается в класс адаптера.
Дальше по коду ядро работает только с ``LLMProvider`` и ``Capabilities``
(ТЗ §17.12): ни одного ``if provider == "gigachat"`` в цикле агента, в речи или
во фронтендах.

Смена профиля не перезапускает процесс: клиент пересоздаётся, история остаётся
(ТЗ §4).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..config import ProviderProfile, Settings, resolve_ca_bundle
from .capabilities import CapabilitiesCache, MemoryCache, cache_key, probe
from .gigachat import GigaChatProvider
from .openai_compat import OpenAICompatProvider
from .provider import Capabilities, LLMProvider, ProviderError, RetryPolicy, TimeoutPolicy

DEFAULT_TIMEOUT_READ_S = 120.0
OPENAI_TIMEOUT_READ_S = 180.0


class ProviderRegistry:
    """Активный профиль, ленивое создание адаптеров, переключение без перезапуска."""

    def __init__(
        self,
        settings: Settings,
        *,
        cache: CapabilitiesCache | None = None,
        ca_bundle: Path | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Собрать реестр.

        Args:
            settings: :class:`chernysh.config.Settings` (уже с наложенным env).
            cache: кэш результатов пробы; ``None`` — свой :class:`MemoryCache`.
            ca_bundle: CA для GigaChat; ``None`` — автопоиск по профилю.
            clock: источник времени для TTL кэша.
        """
        self.settings = settings
        self.cache: CapabilitiesCache = cache if cache is not None else MemoryCache()
        self._ca_bundle = ca_bundle
        self._clock = clock
        self._providers: dict[str, LLMProvider] = {}
        self._active: str = settings.active_name()

    # --- профили -----------------------------------------------------------

    def names(self) -> list[str]:
        """Имена профилей в порядке конфигурации (для ``F4`` и ``--provider``)."""
        return list(self.settings.providers)

    @property
    def active_name(self) -> str:
        return self._active

    def profile(self, name: str | None = None) -> ProviderProfile:
        """Профиль по имени; ``None`` — активный."""
        return self.settings.profile(name or self._active)

    # --- провайдеры --------------------------------------------------------

    def get(self, name: str | None = None) -> LLMProvider:
        """Вернуть провайдер профиля, создав его при первом обращении.

        Args:
            name: имя профиля; ``None`` — активный.

        Returns:
            Готовый адаптер, реализующий ``LLMProvider``.

        Raises:
            ProviderError: профиля нет в конфиге.
        """
        key = name or self._active
        try:
            profile = self.settings.profile(key)
        except KeyError as exc:
            raise ProviderError(
                "validation",
                i18n_key="config.profile_missing",
                detail=key,
                params={"name": key},
            ) from exc
        cached = self._providers.get(key)
        if cached is not None:
            return cached
        built = self._build(key, profile)
        self._providers[key] = built
        return built

    def _build(self, name: str, profile: ProviderProfile) -> LLMProvider:
        """Собрать адаптер по ``kind``. Выбор протокола — только здесь."""
        from ..config import get_secret

        secret = get_secret(name, self.settings)
        caps = self.cached_capabilities(name, profile.model)
        if profile.kind == "gigachat":
            return GigaChatProvider(
                name=name,
                profile=profile,
                secret=secret,
                capabilities=caps,
                ca_bundle=self._ca_bundle or _ca_for(profile),
                timeouts=TimeoutPolicy(read_s=profile.timeout_s or DEFAULT_TIMEOUT_READ_S),
                retry=RetryPolicy(),
            )
        return OpenAICompatProvider(
            name=name,
            profile=profile,
            secret=secret,
            capabilities=caps,
            timeouts=profile.timeout_s or OPENAI_TIMEOUT_READ_S,
            retry=RetryPolicy(server=1),
        )

    def select(self, name: str) -> LLMProvider:
        """Сделать профиль активным; клиент пересоздаётся, история — нет (§4).

        Args:
            name: имя профиля из ``[providers.*]``.

        Returns:
            Новый активный провайдер.

        Raises:
            ProviderError: такого профиля нет.
        """
        provider = self.get(name)
        self._active = name
        return provider

    def forget(self, name: str | None = None) -> None:
        """Сбросить созданный клиент — например, после смены ключа."""
        self._providers.pop(name or self._active, None)

    # --- возможности -------------------------------------------------------

    def cached_capabilities(self, name: str, model: str) -> Capabilities | None:
        """Свежий результат пробы из кэша, если он есть (ТЗ §4.4, TTL 24 ч)."""
        entry = self.cache.get(cache_key(name, model))
        if entry is None or not entry.fresh(self._clock()):
            return None
        return entry.capabilities

    async def refresh_capabilities(self, name: str | None = None, *, force: bool = False) -> Any:
        """Запустить пробу профиля и запомнить результат (:class:`ProbeResult`)."""
        key = name or self._active
        provider = self.get(key)
        result = await probe(
            provider,
            model=self.profile(key).model,
            cache=self.cache,
            force=force,
            clock=self._clock,
        )
        setter = getattr(provider, "set_capabilities", None)
        if callable(setter):
            setter(result.capabilities)
        return result

    # --- жизненный цикл ---------------------------------------------------

    async def aclose(self) -> None:
        """Закрыть все созданные клиенты (выход CLI, остановка web-сервера)."""
        for provider in list(self._providers.values()):
            await provider.aclose()
        self._providers.clear()


def _ca_for(profile: ProviderProfile) -> Path | None:
    path, _ = resolve_ca_bundle(profile.ca_bundle)
    return path


__all__ = ["DEFAULT_TIMEOUT_READ_S", "OPENAI_TIMEOUT_READ_S", "ProviderRegistry"]
