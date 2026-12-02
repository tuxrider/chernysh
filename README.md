# Chernysh

Доступный агентный харнес вокруг языковой модели: диалог плюс инструменты
(файлы, поиск, shell с подтверждением), спроектированный под незрячего
пользователя — только клавиатура, озвучка каждого состояния.

Единственный источник истины по продукту и архитектуре — [docs/TZ.md](docs/TZ.md).
Спецификация GigaChat, из которой взяты факты о провайдере, — [api.yml](api.yml)
(карта файла в приложении A ТЗ).

## Статус

Фаза **Ф0 — скелет** (ТЗ §16): конфигурация, `doctor`, провайдеры GigaChat и
OpenAI-совместимый, проба возможностей, `chernysh ask`. Line-mode и речь — Ф1,
инструменты — Ф2, web GUI — Ф3.

## Быстрый старт

```sh
uv sync                                   # зависимости, Python 3.12
uv run chernysh doctor                     # диагностика: конфиг, CA, keyring, токен
uv run chernysh config set-key --profile gigachat   # ключ авторизации, ввод без эха
uv run chernysh ask "Привет"               # один запрос со стримом
uv run chernysh ask --provider local "Привет"       # любой OpenAI-совместимый сервер
```

## Разработка

```sh
uv run ruff check src tests && uv run ruff format --check src tests
uv run mypy                       # --strict для core/, a11y/, config, i18n (ТЗ §2)
uv run pytest                     # парсеры SSE, refresh токена, маппинг ошибок (ТЗ §14)
```

Кодекс Python в этом репозитории поддержан вендоренными скиллами
(`.agents/skills/`, см. `VENDORED.md`); конфликты с ТЗ решаются в пользу ТЗ.

## Лицензия

GPL-3.0-or-later (см. `LICENSE`). Текст спецификации GigaChat (`api.yml`) —
собственность Сбер; он лежит в репозитории как ссылка на источник фактов для
провайдера, а не как наш код.
