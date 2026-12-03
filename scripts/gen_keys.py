"""Собрать ``docs/keys.md`` из ``a11y/keys.py`` (ТЗ §9, §15 «карта клавиш»).

Запуск: ``uv run python scripts/gen_keys.py`` — переписать файл.
Запуск: ``uv run python scripts/gen_keys.py --check`` — молча проверить, что
файл не отстаёт (это же делает tests/test_keys.py на каждом ``pytest``).

Документ генерируется, а не пишется руками: §9 требует один источник карты,
а расхождение справки приложения и README — именно то, что ломает приёмку П-1.
"""

from __future__ import annotations

import argparse
import contextlib
import sys
from pathlib import Path

if __package__ in (None, ""):  # запуск без установки пакета: python scripts/...
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chernysh.a11y.keys import markdown

#: путь относительно корня репозитория — его же проверяет тест
DOC = Path(__file__).resolve().parents[1] / "docs" / "keys.md"


def _utf8_stdout() -> None:
    """Просим UTF-8 у консоли: без этого статус по-русски — кракозябры (ТЗ §11).

    Windows по умолчанию отдаёт OEM-страницу, а §16 требует кириллицу без
    mojibake в любом выводе программы, включая скрипты сборки документов.
    """
    with contextlib.suppress(Exception):
        sys.stdout.reconfigure(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    """Сгенерировать или проверить ``docs/keys.md``; код возврата — для CI."""
    _utf8_stdout()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="не писать файл, а вернуть 1, если он расходится с картой",
    )
    args = parser.parse_args(argv)
    want = markdown()
    if args.check:
        have = DOC.read_text(encoding="utf-8") if DOC.exists() else ""
        if have != want:
            print(f"{DOC.as_posix()} отстаёт от a11y/keys.py — перегенерируйте", file=sys.stderr)
            return 1
        return 0
    DOC.write_text(want, encoding="utf-8", newline="\n")
    print(f"{DOC.as_posix()}: готово, {len(want.splitlines())} строк")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
