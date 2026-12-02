# Vendored skills

Содержимое этого каталога — скопированные (не форкнутые) скиллы Agent Skills из:

- Репозиторий: <https://github.com/ludo-technologies/python-best-practices>
- Коммит: `fa0d3f58afb8bf56c028bb559e0e7bc1538e079a`
- Лицензия: MIT (© Ludo Technologies LLC) — текст лицензии в исходном репозитории
- Скопировано: 2026-12-02, без `.git`

Pi подхватывает скиллы из `.agents/skills/` рекурсивно по `SKILL.md`, поэтому
каталоги лежат здесь, а не в пользовательском `~/.agents/skills`.

| Скилл | Нужен проекту | Почему |
|---|---|---|
| `coding-standards` | да | ядро на Python: async, pydantic на границах, без глобальных singletons |
| `testing` | да | pytest + фикстуры SSE (ТЗ §14) |
| `tooling` | да | ruff / mypy --strict / pytest / uv (ТЗ §2) |
| `web-application` | нет (оставлен) | FastAPI/SQLAlchemy/Alembic — в Chernysh их нет; активен только по `paths` |
| `data-science` | нет (оставлен) | numpy/pandas — не используется; активен только по `paths` |

## Обновление

```sh
git clone --depth 1 https://github.com/ludo-technologies/python-best-practices.git /tmp/ludo-py
rm -rf .agents/skills/*/ && cp -r /tmp/ludo-py/skills/* .agents/skills/
```

После обновления перечитать `SKILL.md` и синхронизировать конфиги в
`pyproject.toml`; расхождения с ТЗ (например `line-length`: ТЗ §2 требует 100,
скилл рекомендует 88) решаются в пользу ТЗ и фиксируются в `docs/adr/`.
