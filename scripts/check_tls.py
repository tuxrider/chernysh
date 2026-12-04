"""Эмпирическая проверка Ф0: проходит ли TLS к api.giga.chat без бандла Минцифры.

Запуск: ``python scripts/check_tls.py``. Результат идёт в docs/adr/0001 и §19 ТЗ.
"""

from __future__ import annotations

import contextlib
import socket
import ssl
import sys

HOSTS: tuple[tuple[str, int], ...] = (
    ("api.giga.chat", 443),
    ("api.giga.chat", 9443),
    ("ngw.devices.sberbank.ru", 9443),
)


def check(host: str, port: int, context: ssl.SSLContext) -> str:
    try:
        with (
            socket.create_connection((host, port), timeout=10) as sock,
            context.wrap_socket(sock, server_hostname=host) as tls,
        ):
            cert = tls.getpeercert()
            issuer = dict(x[0] for x in cert["issuer"]) if cert else {}
            return f"OK, issuer={issuer.get('organizationName') or issuer.get('commonName')}"
    except ssl.SSLCertVerificationError as exc:
        return f"FAIL verify: {exc.verify_message or exc}"
    except OSError as exc:
        return f"FAIL net: {type(exc).__name__}: {exc}"


def main() -> int:
    # русские системные тексты ошибок идут в вывод: в OEM-странице это кракозябры (§11)
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.reconfigure(encoding="utf-8")
    default = ssl.create_default_context()
    try:
        import certifi

        ca = ssl.create_default_context(cafile=certifi.where())
        ca_name = f"certifi ({certifi.where()})"
    except ImportError:  # pragma: no cover - certifi есть зависимость httpx
        ca, ca_name = default, "system"
    for host, port in HOSTS:
        print(f"{host}:{port} system-store -> {check(host, port, default)}")
        print(f"{host}:{port} {ca_name} -> {check(host, port, ca)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
