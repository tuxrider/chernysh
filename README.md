# Chernysh

Доступный агентный харнес вокруг языковой модели: диалог плюс инструменты
(файлы, поиск, shell и страница в сети — всё с подтверждением), спроектированный
под незрячего пользователя — только клавиатура, озвучка каждого состояния.

Единственный источник истины по продукту и архитектуре — [docs/TZ.md](docs/TZ.md).
Факты о провайдере взяты из официальной спецификации GigaChat (OpenAPI 3.1.1,
портал разработчиков Сбер: <https://developers.sber.ru/portal/products/gigachat-api>).
Её текст — собственность Сбер, поэтому в репозитории он не лежит: разбор и карта
нужных мест — приложение A ТЗ, обоснование и способ положить файл локально —
[ADR-0017](docs/adr/0017-spec-not-in-repo.md).

## Статус

Фаза **Ф2 — инструменты** (ТЗ §16) сделана: все семь инструментов §7 (`list_dir`,
`read_file`, `write_file`, `edit_file`, `search`, `run_shell`, `web_fetch`) в
песочнице, подтверждения с diff-черновком и таймаутом 120 с, `/tools`, `/allow`,
`/deny`, озвученная деградация профиля, если модель не умеет вызовы (ADR-0013).
`web_fetch` не выходит в локальные сети: граница SSRF проверяется до соединения и
на каждом редиректе (ADR-0016).
Рукописная приёмка П‑1: шаги 6.1–6.7 приняты на Windows 11 + NVDA, остаются 7 и 9
и Linux + Orca — `docs/acceptance-p1-f2.md`.
Фаза **Ф3 — web GUI** (ТЗ §10) идёт: `chernysh web` поднимает окно на
`starlette`+`uvicorn` (extra `web`), четыре панели из §10.2, события §3 приходят
по SSE, карта клавиш отдаётся из единого источника (`/api/keys`), выгрузка и
статус — с сервера. Маршруты, «событие → разметка» и ограничения тарифа —
[docs/web.md](docs/web.md); статус шагов — [docs/plan-f3.md](docs/plan-f3.md).
CI-ворота (§14) — [.github/workflows/ci.yml](.github/workflows/ci.yml):
ruff, формат, mypy, pytest, golden на Ubuntu и Windows; axe — следующим шагом.
Дальше по Ф3: подтверждения и клавиши в браузере, axe/Playwright, CI. Ф4 — ход
работы и TUI.
Состояние машины, ворота, как возобновить сессию pi и что осталось —
[docs/handoff.md](docs/handoff.md).

Фаза **Ф1 — line-mode и речь**: интерактивный чат
`chernysh chat` с печатью по предложениям, слэш-командами §9, историей
ввода, речевым выводом (NVDA / SAPI / speechd / журнал) и `speech.log` для
приёмки.

Фаза **Ф0 — скелет**: конфигурация, `doctor`, провайдеры GigaChat и
OpenAI-совместимый, проба возможностей, `chernysh ask`.

## Быстрый старт

```sh
uv sync                                   # зависимости, Python 3.12
uv run chernysh doctor                     # диагностика: конфиг, CA, keyring, речь, история
uv run chernysh config set-key --profile gigachat   # ключ авторизации, ввод без эха
uv run chernysh chat                       # диалог: Enter — отправить, Ctrl+C — стоп
uv run chernysh chat --no-tools            # тот же чат без инструментов §7
uv run chernysh chat --sandbox D:/proj     # корень песочницы и рабочая папка
uv run chernysh ask "Привет"               # один запрос со стримом
uv run chernysh ask --provider local "Привет"       # любой OpenAI-совместимый сервер
```

В чате: `/help` — все команды (и озвучивается), `/speak on|off|answer|trace`,
`/verbosity brief|normal|detailed`, `/tools`, `/allow read_file`, `/repeat`,
`/save md|txt|html`, `/quit`. На вопрос подтверждения — `да`/`нет`/`объясни`
или `Esc` = «нет». Клавиши `F1`–`F9` — в [docs/keys.md](docs/keys.md), речь — в
[docs/speech.md](docs/speech.md), инструменты и песочница — в
[docs/tools.md](docs/tools.md).

## Где что лежит

Данные — в `data_dir()`: на Windows `%LOCALAPPDATA%\chernysh`, на Linux
`~/.local/share/chernysh` (или `XDG_DATA_HOME`); история ввода — в `state_dir()`;
конфиг — в `config_path()` либо там, где стоит `CHERNYSH_CONFIG`.

Переменные окружения (ТЗ §5) бьют конфиг: `CHERNYSH_PROVIDER` (активный
профиль), `CHERNYSH_CONFIG` (путь к `config.toml`), `GIGACHAT_CREDENTIALS`,
`GIGACHAT_SCOPE`, `GIGACHAT_MODEL`, `GIGACHAT_CA_BUNDLE_PATH` (имена совместимы
с официальным SDK), `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL`.
`NO_COLOR` — обещание не красить (§11); наш вывод плоский и без неё.

| Файл | Что в нём | В git? |
|---|---|---|
| `data.db` | история диалогов (ТЗ §6.3) и кэш пробы возможностей (§4.4, сутки) | нет |
| `speech.log` | журнал речи — то, что ушло в озвучку (нужно для приёмки П‑1) | нет |

`chernysh doctor` показывает оба пути и состояние истории; `--probe` принудительно
повторяет пробу и обновляет кэш в `data.db`, поэтому следующий запуск не тратит
запросы на профиль.

## Разработка

```sh
uv run ruff check src tests scripts && uv run ruff format --check src tests scripts
uv run mypy                       # --strict для core/, a11y/, config, i18n (ТЗ §2)
uv run pytest                     # парсеры SSE, refresh токена, chunker, речь, чат (ТЗ §14)
uv run pytest -m golden           # только golden-строки речи §8.2
uv run python scripts/gen_keys.py # карта клавиш docs/keys.md из a11y/keys.py
```

Кодекс Python в этом репозитории поддержан вендоренными скиллами
(`.agents/skills/`, см. `VENDORED.md`); конфликты с ТЗ решаются в пользу ТЗ.

## Лицензия

GPL-3.0-or-later (см. `LICENSE`). Текст спецификации GigaChat — собственность
Сбер; в репозитории его нет, а есть разбор фактов: приложение A ТЗ, §4 и
ADR-0001…0005 (ADR-0017).
