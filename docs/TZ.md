# ТЗ: Chernysh — доступный агентный харнес (GigaChat + OpenAI-совместимые API)

| | |
|---|---|
| Статус | v1.1, к исполнению |
| Источник | разбор спецификации GigaChat (OpenAPI 3.1.1; текст вне репозитория — ADR-0017) + согласованные решения |
| Провайдеры | `gigachat` (нативный, дефолт) и `openai` (любой OpenAI-совместимый: Ollama, LM Studio, llama.cpp, vLLM, OpenRouter, DeepSeek…), смена без перезапуска |
| Целевые ОС | Windows 10/11 x64, Linux x86_64 (Ubuntu 22.04+, Fedora 39+) |
| Целевые пользователи | незрячие и слабовидящие, работают только с клавиатуры |
| Скринридеры | NVDA (+ Firefox/Chromium) — Windows; Orca (+ Firefox) — Linux; брайль-дисплей через скринридер |
| Язык UI и речи | русский (по умолчанию), строки через `i18n`, en — задел |

Документ — единственный источник истины для исполнителя. Любое отклонение от него оформляется ADR в `docs/adr/` и правкой этого файла в том же коммите.

---

## 1. Продукт

Chernysh — консольный и оконный «харнес» вокруг языковой модели: диалог **плюс инструменты** (файлы, поиск, shell с подтверждением), где весь интерфейс спроектирован под незрячего пользователя: клавиатура, озвучка каждого состояния, линейный текст, никакой информации, доступной только зрением. Модель — подключаемая: GigaChat (нативный протокол по `api.yml`) или любой OpenAI-совместимый сервер, в том числе локальный (офлайн, без ключа и без утечки данных).

Три фронтенда на одном ядре:

1. `chernysh chat` — line-mode, основной и самый доступный режим.
2. `chernysh web` — локальный четырёхпанельный GUI в браузере (главный GUI).
3. `chernysh tui` — Textual-зеркало для зрячих коллег и low vision; профиль `reader-safe` для незрячих.

### 1.1. Не-цели v1

- Мультипользовательность, серверы, аккаунты, синхронизация.
- Голосовой ввод и self-voicing TTS (заложить интерфейс, реализовать в Ф5+).
- Мобильные платформы, macOS (только не ломать архитектуру).
- Собственный редактор кода, LSP, git-UI.
- Запрос собственного chain-of-thought. Исключение: если провайдер сам отдаёт `reasoning_content` (vLLM/DeepSeek/Ollama-thinking), он показывается в панели «Ход работы» с честной пометкой источника (`§4.3–4.4`).

### 1.2. Инварианты (нарушение = баг)

1. Ни одно действие недоступно только мышью.
2. Ни одно изменение состояния не происходит без озвучки или явной доступной альтернативы.
3. В любой момент `Esc` останавливает генерацию и речь; ничего не теряется.
4. Озвучивается не более одной панели одновременно.
5. Секреты (ключ авторизации, токен) никогда не попадают в озвучку, лог, транскрипт и экспорт.
6. Ядро не зависит от фронтенда; фронтенд не содержит бизнес-логики.
7. Приложение работает без сети в части истории/настроек; ошибки сети озвучиваются человеческим языком.

---

## 2. Архитектура

```
src/chernysh/
  __main__.py          typer: chat | web | tui | ask | config | doctor
  config.py            pydantic-settings, keyring, пути XDG/AppData
  i18n/{__init__,ru,en}.py
  core/
    events.py          модели событий + EventBus (asyncio.Queue)
    provider.py        Protocol LLMProvider + общие модели Message/ToolCall/Capabilities
    gigachat.py        kind="gigachat": OAuth, SSE v1/v2, retry, CA, отмена
    openai_compat.py   kind="openai": Bearer, SSE chat.completions, tools, reasoning
    capabilities.py    автопроба возможностей провайдера + кэш
    registry.py        профили провайдеров, активный провайдер, переключение
    agent.py           цикл сообщений, tool-calling, лимиты шагов
    session.py         sqlite: сессии, сообщения, события, FTS5
    export.py          .md / .txt / .html
    tools/{base,runtime,fs,shell,search,webfetch}.py
  a11y/
    keys.py            ЕДИНЫЙ источник карты клавиш (Key enum + хендлеры)
    announce.py        очередь, приоритеты, barge-in
    speakable.py       нормализация текста для речи
    chunker.py         нарезка стрима на предложения
    backends/{log,sapi,speechd,nvda,player}.py
  frontends/
    cli.py             line-mode
    tui.py             Textual
    web/{server.py,static/{index.html,app.js,app.css}}
  voice/               заглушки интерфейсов (PTT, VAD, ASR, TTS) — Ф5
tests/
  fixtures/sse/*.txt   записанные ответы: GigaChat v1/v2, OpenAI (текст, tools, reasoning)
  test_*.py
docs/{TZ.md,adr/,keys.md,speech.md}
packaging/{windows/inno.iss,linux/chernysh.desktop,pyinstaller/*.spec}
```

Правила зависимостей: `frontends → core, a11y`; `core → (только stdlib + httpx + pydantic + sqlite3)`; `core` **не импортирует** `frontends` и не печатает в stdout.

Обязательные зависимости: `httpx`, `pydantic>=2`, `pydantic-settings`, `typer`, `keyring`, `textual` (только для tui), `starlette`+`uvicorn` (только для web). Всё остальное — с обоснованием в ADR.

Python 3.12, `uv`, `src`-layout, `ruff` (line-length 100), `mypy --strict` для `core/` и `a11y/`.

---

## 3. Контракт событий

Ядро публикует в шину плоские события. Фронтенды и канал речи подписываются, но не запрашивают состояние напрямую.

```python
class Event(BaseModel):
    schema_version: int = 1
    seq: int
    ts: str                     # ISO-8601 UTC
    session_id: str
    type: Literal["status","delta","sentence","reasoning","tool_call","tool_result",
                  "approval_request","approval_result","usage","error","done","explain",
                  "notice"]
    payload: dict[str, Any]
```

| type | payload | Кто потребляет |
|---|---|---|
| `status` | `{"state":"connecting"\|"generating"\|"idle"\|"cancelled"}` | статус-бар, речь (low) |
| `delta` | `{"text":"..."}` | «Ответ» (визуально), chunker |
| `sentence` | `{"text":"...","index":N}` | «Ответ», речь, Web `<li>` |
| `reasoning` | `{"text":"...","source":"provider"}` — только если провайдер отдаёт `reasoning_content` | «Ход работы», **в речь не идёт** |
| `tool_call` | `{"step":N,"name":"read_file","args":{...},"call_id":"..."}` | «Ход работы», речь (low) |
| `tool_result` | `{"call_id":"...","ok":bool,"summary":"...","elapsed_ms":N}` | «Ход работы» |
| `approval_request` | `{"id":"...","kind":"shell"\|"write"\|"edit","title":"...","detail":"...","options":["да","нет","объясни"]}` | фронтенд + речь (urgent) |
| `approval_result` | `{"id":"...","decision":"yes"\|"no"\|"explain"}` | «Ход работы»; речь при `decision="no"` — `Действие отменено.` (ADR-0010) |
| `usage` | `{"prompt":N,"completion":N,"total":N,"model":"..."}` | статус-бар |
| `error` | `{"code":"auth"\|"rate_limit"\|"network"\|"validation"\|"server"\|"internal","message":"...","retry_in":N\|null,"spoken":"..."}` | все, речь (urgent) |
| `done` | `{"sentences":N,"elapsed_ms":N,"finish_reason":"stop"\|"length"\|"cancelled"}` | все, речь (normal) |
| `explain` | `{"text":"..."}` | «Ход работы» |
| `notice` | `{"text":"...","keys":["cap.degraded.tools",...]}` | все, речь (normal); один раз на профиль+модель — ADR-0013 |

Правило: `spoken` (готовая фраза для речи) формируется в ядре через `i18n`, фронтенд её не сочиняет.

---

## 4. Провайдеры

Провайдер — подключаемый модуль за одним `Protocol`. Ядро не знает, GigaChat это или локальная модель: всё различие — в адаптере и в наборе возможностей (`Capabilities`). Выбор — `F4`/`--provider`/`CHERNYSH_PROVIDER`, без перезапуска (клиент пересоздаётся, история остаётся).

```python
class LLMProvider(Protocol):
    kind: Literal["gigachat", "openai"]
    name: str                      # имя профиля из конфига

    async def capabilities(self) -> Capabilities: ...
    async def models(self) -> list[str]: ...
    async def chat(self, req: ChatRequest) -> AsyncIterator[ProviderEvent]: ...
    async def count_tokens(self, messages: list[Message]) -> int | None: ...
```

`ProviderEvent` — `delta`, `reasoning`, `tool_call`, `usage`, `finish`; адаптер маппит их в общие `Event` (§3). Добавление третьего протокола (Anthropic и пр.) не должно требовать правок ядра — только новый файл в `core/`.

### 4.1. GigaChat: факты из `api.yml` (использовать как есть)

| Что | Значение | Строка |
|---|---|---|
| База | `https://api.giga.chat/v1` (у `/chat/completions` и `/v2/chat/completions` — сервер `https://api.giga.chat`) | 66–67, 1454 |
| OAuth | `POST https://ngw.devices.sberbank.ru:9443/api/v2/oauth`, `Authorization: Basic base64(client_id:secret)`, обязательный `RqUID` = uuid4, `Content-Type: application/x-www-form-urlencoded`, тело `scope=GIGACHAT_API_PERS\|B2B\|CORP` | 256+ |
| Токен | `access_token` + `expires_at` (unix, ~30 мин). **Внимание:** в `api.yml` поле описано дважды и в разных единицах — пример `1679471442` (секунды, строки 39–40) и `Token.expires_at` «в миллисекундах» `1739784663483` (строка 2523). Нормализация по величине — ADR-0001 | info, 2523 |
| Чат v1 | `POST /v1/chat/completions`: `model`, `messages[{role,content}]`, `stream`, `update_interval`, `functions`,`function_call`, `attachments`, `response_format`, `profanity_check`, `flags` | 954, 2071 |
| Чат v2 | `POST /v2/chat/completions`: `messages[].content = [{text},{files}]`, `tools[{functions:{specifications:[...]}}]`, `tool_config{mode:auto\|forced, function_name\|tool_name}`, `model_options{temperature,top_p,max_tokens,response_format,parallel_tool_calls}`, `stream`, `update_interval` | 1454, 2735, 2808, 2856 |
| Поток v1 | SSE `data: {...}` … `data: [DONE]` | 2035 |
| Поток v2 | SSE `event: response.message.delta` / `response.message.done` (+ `response.tool.in_progress`, `response.tool.completed`), **без `[DONE]`** | 1454 |
| Ответ v2 (живой) | `GigaChat-2:2.0.30.01` кладёт текст в верхний `messages[].content[].text`, а не в `choices[].delta`, как в примере спеки; `content` в запросе обязан быть массивом — строка даёт `400 invalid JSON syntax`. Обе формы читаются, ADR-0020 | замер 2026-12-04 |
| Второй круг (живой) | результат функции — только валидный JSON (`{"text": …}`); `arguments` возвращается объектом; `function_result` без парного `assistant{function_call}` отвергается (422). ADR-0021 | замер 2026-12-04 |
| Файлы | `GET /files` (список), `POST /files` (multipart `file`, `purpose=general`) → `id`; в сообщении `attachments: [{file_id, access:"private"}]` (v1) или `content[].files` (v2); `GET /files/{file}` (метаданные), `GET /files/{file_id}/content`, удаление — `POST /files/{file}/delete` (не `DELETE`); поддерживаются txt/pdf/docx/epub/xlsx, изображения, аудио mp3/wav/ogg/opus/m4a/webm | 564, 620, 760, 819, 856 |
| Прочее | `GET /models`, `GET /models/{model}`, `GET /balance`, `POST /tokens/count`, `POST /embeddings`, `POST /functions/validate`, `GET/POST /batches`, `GET /ai/check` | 494, 920, 424, 352, 1170, 1343, 1247, 1122 |
| Заголовки | `X-Client-ID`, `X-Request-ID`, `X-Session-ID`, `User-Agent` (рекомендуется, помогает избежать ошибки авторизации) | 256+ |

**Чего в спецификации нет:** полей reasoning/CoT, эндпоинтов ASR/TTS. Не выдумывать.

### 4.2. GigaChat: клиент

- `async httpx.AsyncClient`, TLS: `verify=<ca_bundle>`; CA ищется в порядке: `GIGACHAT_CA_BUNDLE_PATH` → `packaging/certs/russian_trusted_root_ca.pem` рядом с пакетом → системный store. При ошибке сертификата — озвученная подсказка, а не трейсбек.
- Единый `_access_token` в памяти процесса + `asyncio.Lock()` (single-flight).
- Refresh за **300 с** до `expires_at`; при `401` — принудительный refresh и ровно один повтор запроса.
- Ретраи: `429` → `Retry-After` либо экспонента 1/2/4 с + джиттер 0–250 мс, максимум 3; `5xx` и сетевые — 2 попытки; `400/404/422` — без ретраев.
- Таймауты: connect 10 с, read 120 с (стрим), total 300 с. Отмена — `task.cancel()` + закрытие потока; событие `done` с `finish_reason="cancelled"`.
- Версия протокола: v2 по умолчанию для `GigaChat-2*`/`GigaChat-3*`, v1 как fallback при `404`/`422` на неподдерживаемые поля; конфиг `api_protocol = "auto"|"v1"|"v2"`.
- `update_interval`: в конфиге — **миллисекунды** (`600`), в API — **секунды**
  (`api.yml`: «минимальный интервал в секундах», строки 2173 v1 / 2808 v2),
  адаптер конвертит `600 → 0.6`; в v1 поле на верхнем уровне запроса, в v2 —
  внутри `model_options`. Снижает «заикание» речи; в `ask` и пайпах — 0.
  Обоснование — ADR-0003.
- Все запросы с `X-Request-ID` = uuid4 (для логов поддержки), `User-Agent: chernysh/<version>`.

### 4.3. OpenAI-совместимый провайдер (`kind = "openai"`)

Обслуживает любой сервер с `POST {base_url}/chat/completions`: Ollama (`/v1`), LM Studio, llama.cpp server, vLLM, SGLang, OpenRouter, DeepSeek, Together, корпоративные шлюзы. Никаких SDK — только httpx: SDK тянут схемы и ломают таймауты/отмену.

**Запрос**

- `Authorization: Bearer <key>` — только если ключ непустой (локальные серверы без ключа); ключ — из `keyring`, имя записи `chernysh:<profile>`.
- Заголовки профиля из `headers` (например, `HTTP-Referer`/`X-Title` для OpenRouter).
- Тело: `model`, `messages`, `stream: true`, `stream_options: {"include_usage": true}`, `temperature`, `top_p`, `max_tokens`.
- Если сервер отвечает `400` с упоминанием `max_completion_tokens` — повторить с ним и запомнить флаг в профиле.
- `tools: [{"type":"function","function":{name,description,parameters}}]`, `tool_choice: "auto"`. Для моделей без tools — не отправлять (см. §4.4).
- `response_format`: если поддерживается — `{"type":"json_schema","json_schema":{name,schema,strict}}`; иначе `{"type":"json_object"}`; иначе не отправлять. Выбор — по capabilities, не по угадыванию.
- Файлы/изображения: `content` как массив, изображение — `image_url` с `data:` URI (base64, лимит 10 МБ, ресайз до 2048 px по большей стороне через Pillow — опциональная зависимость, ADR).

**Поток SSE**

- Строки `data: <json>`, терминатор `data: [DONE]`; комментарии `: keep-alive` игнорировать; пустые строки — разделители.
- `choices[0].delta.content` может быть `null` — пропускать без потери.
- `delta.tool_calls[]` приходят **фрагментами**: собирать по `index`, `id` берётся из первого фрагмента, `function.name` — из первого, `function.arguments` — **конкатенируется**; событие `tool_call` испускается только после `finish_reason == "tool_calls"`, частичные вызовы наружу не отдаются.
- `delta.reasoning_content` (vLLM/DeepSeek) или `delta.reasoning` (Ollama thinking) → события `reasoning`; в речь не идут, только панель «Ход работы» с пометкой «источник: провайдер».
- `finish_reason`: `stop|length|tool_calls|content_filter`; `content_filter` → `error{code:"validation", spoken:"Ответ заблокирован фильтром провайдера."}`.
- `usage` приходит в последнем чанке только при `include_usage`; если его нет — оценка `len(text)//4`, `estimated: true`, в озвучку не идёт.
- Сервер может проигнорировать `stream` и вернуть целый JSON (`content-type: application/json`) — обработать как не-потоковый ответ без ошибки.

**Таймауты и ретраи** — как в §4.2, но read=180 с (первый токен локальной модели бывает медленным), ретраев на `5xx` — 1.

**Ошибки** `{"error":{"message","type","code"}}` маппятся по HTTP-коду в §4.5; `code=insufficient_quota` → отдельная озвучка «Закончилась квота провайдера.»

**Модели** — `GET {base_url}/models` (`data[].id`); если эндпоинт недоступен — профиль работает с явно заданным `model`.

### 4.4. Возможности и деградация

| Возможность | GigaChat | OpenAI-совместимый | Определение |
|---|---|---|---|
| `stream` | v1/v2 — да | обычно да | при ошибке — фолбэк на не-потоковый |
| `tools` | v2 — да, v1 — `functions` | зависит от модели | проба (ниже), кэш 24 ч |
| `parallel_tool_calls` | `model_options` | параметр OpenAI | по умолчанию **выключено** |
| `json_schema` | `response_format.strict` | OpenAI/vLLM — да, Ollama/llama.cpp — частично | фолбэк `json_object` → без формата |
| `reasoning_content` | нет (в `api.yml` отсутствует) | зависит | показывать, если пришло |
| `images/files` | загрузка `/files` + `attachments` | `image_url` data-URI | по наличию файла |
| `token_count` | `POST /tokens/count` | нет → оценка `len//4` | `count_tokens() -> None` = оценка |

**Проба возможностей** (`capabilities.py`): `max_tokens=1`, `temperature=0`, фиктивный tool `chernysh_probe`, таймаут 8 с, один раз на профиль+модель, результат в `settings` (`capabilities:<profile>:<model>`, TTL 24 ч). `chernysh doctor --probe` запускает принудительно и озвучивает итог одной фразой.

**Правила деградации** (озвучивается один раз за сессию, дальше — тихо):

- нет `tools` → режим диалога: «Модель не поддерживает инструменты. Работаю в режиме диалога.»; вызовы инструментов в истории помечаются как текстовые пояснения.
- нет `stream` → «Модель отвечает целиком, придётся подождать.»; `#answer` получает всё сразу, `aria-busy` до `done`.
- нет `json_schema` → инструменты разбираются из текста только при валидном JSON и с подтверждением (никогда не выполнять догадки).
- нет `token_count` → обрезка истории по грубой оценке (символы/4) с запасом 20 %.

### 4.5. Маппинг ошибок в речь

| Код | `error.code` | Озвучка (`spoken`) | Ретрай |
|---|---|---|---|
| 401 после refresh | `auth` | «Ключ доступа не принят. Проверьте ключ в настройках.» | нет |
| 403 | `auth` | «Нет доступа к модели. Проверьте тариф.» | нет |
| 402 / `insufficient_quota` | `auth` | «Закончилась квота провайдера.» | нет |
| 404 | `validation` | «Модель недоступна. Выберите другую, клавиша F4.» | нет |
| 413/422 | `validation` | «Запрос слишком большой или неверный. Сократите текст или разбейте его на части.» | нет |
| 429 | `rate_limit` | «Превышен лимит запросов. Повторю через N секунд.» | да, 3 |
| 5xx | `server` | «Сервис недоступен. Повторяю, попытка N из 3.» | да, 2 |
| сеть/таймаут | `network` | «Нет связи с сервером. Проверьте подключение.» | да, 2 |
| проверка сертификата (TLS) | `cert` | «Сертификат сервера не пройден: нужен корневой сертификат Минцифры. Укажите путь к бандлу: GIGACHAT_CA_BUNDLE_PATH или ca_bundle в профиле.» | нет |

Базовые фразы общие для всех провайдеров; адаптер может добавить одно уточнение (для GigaChat на `404`: «Попробуйте GigaChat-2.»; для `openai` на `401`: «Проверьте base_url и ключ.»). Golden-тесты проверяют базовую часть.

---

## 5. Конфигурация и секреты

Файл `%APPDATA%\chernysh\config.toml` / `$XDG_CONFIG_HOME/chernysh/config.toml`:

```toml
[provider]
active = "gigachat"          # имя активного профиля, F4 меняет на лету

[providers.gigachat]           # kind = "gigachat" — нативный протокол по api.yml
kind = "gigachat"
model = "GigaChat-2"
protocol = "auto"             # auto | v1 | v2
scope = "GIGACHAT_API_PERS"
ca_bundle = ""                # пусто = автопоиск
update_interval_ms = 600
temperature = 0.3
max_tokens = 1200

[providers.local]              # kind = "openai" — любой OpenAI-совместимый сервер
kind = "openai"
base_url = "http://127.0.0.1:11434/v1"
model = "qwen2.5:14b"
api_key = ""                  # пусто = без заголовка Authorization
supports = []                 # [] = автопроба; можно ["stream","tools"]
timeout_s = 180

[providers.openrouter]
kind = "openai"
base_url = "https://openrouter.ai/api/v1"
model = "deepseek/deepseek-chat"
headers = { "X-Title" = "Chernysh" }

[agent]
sandbox_root = "~"
max_steps = 12
approve = "always"         # always | writes | never(не рекомендуется)
tool_timeout_s = 30

[speech]
source = "sr"              # sr | tts | off  (чем говорим: экран / свой синтез / молчать)
backend = ""               # пусто = автовыбор §8; nvda|sapi|speechd|player|log (ADR-0011)
verbosity = "normal"       # brief | normal | detailed
rate = 0                   # -100..100, 0 = как настроено в скринридере

[ui]
theme = "high-contrast"    # high-contrast | system
font_scale = 1.0
```

Переменные окружения: `CHERNYSH_PROVIDER`, `CHERNYSH_CONFIG`, `GIGACHAT_CREDENTIALS`, `GIGACHAT_SCOPE`, `GIGACHAT_CA_BUNDLE_PATH`, `GIGACHAT_MODEL` (совместимы с официальным SDK), `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL` (стандартные для OpenAI-совместимых), `NO_COLOR`. Приоритет: env > профиль в конфиге > значения по умолчанию. Если `OPENAI_BASE_URL` задан, а профиля `local` нет — он создаётся на лету.

Секреты — только в `keyring` (Windows Credential Manager / Secret Service), по записи на профиль: `chernysh:gigachat`, `chernysh:openrouter`. `chernysh config set-key [--profile X]` читает секрет без эха и без истории. Резервный путь для GigaChat — `GIGACHAT_CREDENTIALS`; записывать в лог сам факт наличия значения запрещено. Мастер `chernysh config add-provider` спрашивает шаги озвученно (kind → base_url → model → ключ) и делает пробу.

`chernysh doctor` печатает и озвучивает отчёт: версия, ОС, наличие CA, доступность keyring, активный провайдер и его профиль, токен получен/нет, модель, проба возможностей (`stream/tools/json/reasoning`), доступность `base_url` (TCP-коннект 2 с для локальных), скринридер обнаружен, бэкенд речи, права на sandbox, состояние sqlite.

Для каждого профиля в отчёте — одна строка статуса и одна озвученная фраза: «GigaChat, модель GigaChat-2, токен получен, инструменты есть.» / «Локальный сервер не отвечает по адресу … .»

---

## 6. Ядро: агент

### 6.1. Цикл

1. Сборка `messages`: system-промпт (первым!) + история сессии (последние N=20 сообщений, с обрезкой по токенам через `count_tokens()` — `/tokens/count` у GigaChat, оценка `len//4` у остальных).
2. Запрос через активный провайдер: `tools` (GigaChat v2), `functions` (GigaChat v1) или `tools[].function` (OpenAI-совместимые) — конвертация в адаптере. Стрим → `delta` → chunker → `sentence`.
3. Если модель вернула вызов инструмента: `tool_call` → проверка политики → при необходимости `approval_request` (ждём решение) → исполнение → `tool_result` → повтор запроса с результатом.
4. Лимит `max_steps`; на превышении — `error` (`server`) с внятной фразой и остановка.
5. `usage` → `done`.

Отмена: `Esc`/`Ctrl+C` → отмена текущего шага, сохранение частичного ответа в историю с пометкой «остановлено», `done{finish_reason:"cancelled"}`.

### 6.2. Системный промпт (обязательные требования)

- Отвечать по-русски, если пользователь не попросил иначе.
- Никакого Markdown-оформления в ответе: списки — через тире и перевод строки, без `**`, `#`, таблиц. Причина: скринридер читает `**` и `|` как мусор. Форматирование допустимо только по явному запросу «покажи таблицей/кодом».
- Формулы — словами; при необходимости LaTeX — отдельным блоком с пометкой.
- Длина: кратко по умолчанию, развёрнуто по запросу.
- Не выводить пути и команды без пояснения, что они делают.
- Не притворяться, что выполнил действие, без вызова инструмента.

Отдельный промпт `explain` (`F9`): «Объясни в трёх пунктах, на чём основан предыдущий ответ. Без вступлений.» `max_tokens=250`.

### 6.3. Хранилище

`sqlite` в `%APPDATA%\chernysh\data.db` / `$XDG_DATA_HOME/chernysh/data.db`, `journal_mode=WAL`, `busy_timeout=5000`:

```sql
CREATE TABLE sessions(id TEXT PRIMARY KEY, title TEXT NOT NULL, model TEXT,
                      created_at TEXT, updated_at TEXT, system_prompt TEXT);
CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,
                      role TEXT, kind TEXT DEFAULT 'text', content TEXT,
                      created_at TEXT, tokens_in INTEGER, tokens_out INTEGER,
                      meta TEXT);
CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,
                    seq INTEGER, ts TEXT, type TEXT, payload TEXT);
CREATE VIRTUAL TABLE messages_fts USING fts5(content, content='messages', content_rowid='id');
CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX idx_messages_session ON messages(session_id, id);
```

Запись сообщений — **до** начала стрима (гарантия «ничего не теряется»). Экспорт: `.md` (с разметкой), `.txt` (plain, для брайля/скринридера), `.html` (семантический, читаемый).

---

## 7. Инструменты

Формат описания задаётся одним `ToolSpec` в `tools/base.py`: в GigaChat v2 — `tools[].functions.specifications[]`, в v1 — `functions[]`, в OpenAI-совместимых — `tools[].function`. Конвертация — в адаптере провайдера; инструменты и их политики не зависят от протокола. Каждый инструмент: `name`, `description`, `parameters` (JSON Schema), таймаут, лимит вывода, политика подтверждения.

| tool | Аргументы | Политика | Лимиты |
|---|---|---|---|
| `list_dir` | `path`, `depth=1` | без подтверждения | 200 записей |
| `read_file` | `path`, `start_line`, `max_lines=200` | без подтверждения | 20 КБ, отказ на бинарных |
| `write_file` | `path`, `content` | подтверждение (diff) | 200 КБ |
| `edit_file` | `path`, `old_string`, `new_string` | подтверждение (diff) | — |
| `search` | `query`, `glob`, `max_results=50` | без подтверждения | 50 совпадений, 20 строк контекста |
| `run_shell` | `command`, `timeout_s=30` | **всегда** подтверждение | 100 строк вывода, обрезка с «вывод обрезан, N строк» |
| `web_fetch` | `url` | подтверждение при первом домене | 200 КБ, только текст, запрет localhost/private IP |

Безопасность:

- Все пути резолвятся и проверяются на префикс `sandbox_root` (после `realpath`, с учётом symlink). Выход за пределы — `error{code:"validation"}` и озвученный отказ.
- `run_shell`: без `shell=True` по умолчанию; `cwd=sandbox_root`; чистка окружения (`GIGACHAT_*` не передавать); запрет интерактивных программ; kill по таймауту с озвучкой «команда прервана по таймауту».
- Секреты маскируются в выводе инструментов (`Bearer …`, `Basic …`, 32+ hex/base64).

Подтверждение (обязательный UX):

- Текст: «Требуется подтверждение. Изменить файл `src/app.py`: добавлено 3 строки, удалено 1. Да, нет или объясни.»
- Ввод принимается как `д/н/да/нет/y/n/esc`, а также кнопками 1/2/3 в web.
- «Объясни» — повтор озвучки с деталями (полный diff построчно, для shell — что делает команда).
- Таймаут подтверждения = 120 с, затем автоматический отказ с озвучкой «Подтверждение не получено, действие отменено».

---

## 8. Канал речи

```python
def announce(text: str, *, priority: Literal["urgent","normal","low"],
             pane: Literal["dialog","trace","answer"] | None = None) -> None: ...
```
Бэкенды (выбор автоматически, переопределяется `--speech-backend`):

| Бэкенд | Условие | Механика |
|---|---|---|
| `nvda` | Windows, NVDA запущена и `nvdaControllerClient64.dll` доступна (рядом с NVDA или в PATH) — с NVDA она не ставится, ADR-0018 | ctypes: `nvdaController_testIfRunning`, `speakText`, `cancelSpeech` |
| `sapi` | Windows, NVDA нет / `speech.source=tts` | SAPI5 (`comtypes`/`pyttsx3`) |
| `speechd` | Linux, доступен `libspeechd` | `spd_open`, `spd_say` с `SPD_PRIORITY_IMPORTANT`/`MESSAGE`, `spd_cancel` |
| `player` | Linux без speechd | воспроизведение офлайн-TTS (Piper/RHVoice) — Ф5 |
| `log` | всегда доступен, дефолт в тестах | запись в `speech.log` |

Правила:

1. `urgent` прерывает текущую речь; `normal` — встаёт в очередь, но не прерывает; `low` — только если очередь пуста ≥ 700 мс.
2. Одна панель-источник (см. `F7`): события других панелей в речь не попадают.
3. `Esc` и любое нажатие в PTT-режиме → `cancel()`.
4. Речь никогда не содержит: `**`, `` ` ``, `#`, `|`, `→`, URL-кодировок, эмодзи, hex-токенов.
5. `speakable.py`: пути произносятся по сегментам («C, двоеточие, обратный слэш, Users, …»), `snake_case` → «снейк кейс» словами, даты `25.03.2024` → «двадцать пятого марта две тысячи двадцать четвёртого», числа с пробелами — как есть, аббревиатуры (`т.д.`, `т.п.`, `см.`, `рис.`) раскрываются, латиница в кириллическом тексте читается по буквам либо целиком (настройка `verbosity`).
6. Код и таблицы в речь не идут целиком: «Фрагмент кода, четыре строки. Сказать полностью?» (по `F9`/«да»).

### 8.1. Chunker (общий для speech и web)

Буфер; сброс в `sentence` при:

- `.!?…` + пробел/конец строки, **если** это не сокращение (`г.`, `т.д.`, `руб.`, `см.`, `рис.`, `др.`, `ул.`, `дд.`) и не «точка между цифрами» (`3.14`, `1.2.3`);
- переводе строки;
- длине ≥ 160 символов (режем по последней запятой/пробелу);
- паузе стрима ≥ 500 мс.

Никогда не резать внутри ```` ``` ````-блока и внутри `inline code`.

### 8.2. Golden-строки (тестируются буквально)

| Событие | Текст |
|---|---|
| начало | `Отправляю запрос.` (low) |
| первый шаг инструмента | `Шаг 2. Читаю файл README.md.` (low, только `detailed`) |
| готово | `Ответ готов. Пять предложений.` (normal) |
| отмена | `Остановлено.` (normal) |
| подтверждение | `Требуется подтверждение. Изменить файл src/app.py: добавлено 3 строки, удалено 1. Да, нет или объясни.` (urgent) |
| отказ | `Действие отменено.` (normal) |
| ошибка лимита | `Превышен лимит запросов. Повторю через 12 секунд.` (urgent) |
| сводка панели | `Панель Ход работы. Двенадцать шагов, две ошибки.` (normal) |
| панель пуста | `Панель Ход работы пуста.` (normal) |

Числа в этих строках — словами до 20, дальше цифрами (решение TTS-бэкенда не использовать).

Реализация (§17) различает: строки, напечатанные в таблице, повторяются дословно
— поэтому в строке подтверждения счётчик цифрами, а в сводке панели словами;
общее правило п. 4 действует для фраз, которые ядро собирает из событий.
Расхождение и обоснование — ADR-0015, golden-проверки —
`tests/test_spoken_golden.py`, `tests/test_tools_fs.py`.

---

## 9. Карта клавиш (единый источник — `a11y/keys.py`)

| Клавиша | Действие | CLI | Web | TUI |
|---|---|---|---|---|
| `Enter` | отправить (в web — `Ctrl+Enter`) | ✔ | ✔ | ✔ |
| `Ctrl+Enter` | отправить из многострочного поля | ✔ | ✔ | ✔ |
| `Esc` | остановить генерацию и речь; в подтверждении = «нет» | ✔ | ✔ | ✔ |
| `F1` / `Ctrl+/` | все команды и клавиши (озвучивается) | ✔ | ✔ | ✔ |
| `F2` | повторить последнее предложение | ✔ | ✔ | ✔ |
| `F3` | копировать последний ответ | ✔ | ✔ | ✔ |
| `F4` | провайдер и модель: список, озвучка, смена без перезапуска | ✔ | ✔ | ✔ |
| `F6` / `Shift+F6` | следующая / предыдущая панель | — | ✔ | ✔ |
| `Alt+1…4` | Диалоги / Диалог / Ход работы / Ответ | — | ✔ | ✔ |
| `F7` | источник озвучки: Ответ → Ход работы → Выкл | ✔ | ✔ | ✔ |
| `F8` | подробность: кратко → обычно → подробно | ✔ | ✔ | ✔ |
| `F9` | «Объясни ответ» | ✔ | ✔ | ✔ |
| `Ctrl+N` | новый диалог | ✔ | ✔ | ✔ |
| `Ctrl+S` | сохранить/экспорт (выбор формата озвучивается) | ✔ | ✔ | ✔ |
| `Ctrl+L` | список диалогов | ✔ | ✔ | ✔ |
| `Ctrl+P` | палитра команд (фильтр, озвучка числа результатов) | — | ✔ | ✔ |
| `Ctrl+Shift+S` | статус: модель, токены, баланс | ✔ | ✔ | ✔ |

Конфликты: не использовать сочетания NVDA (`NVDA+…`) и Orca (`Orca+…`), а также `Ctrl+Alt+…` (перехватывается средой). Проверять на обеих ОС.

CLI-команды слэшем (с автодополнением и озвучкой подсказки): `/help`, `/new`, `/sessions`, `/open N`, `/model X`, `/provider X`, `/stop`, `/repeat`, `/save md|txt|html`, `/speak on|off|answer|trace`, `/verbosity …`, `/explain`, `/status`, `/key`, `/quit`.

---

## 10. Web GUI (основной)

### 10.1. Раскладка

```
┌ header: модель · токены · баланс · состояние ─────────────────────────────┐
│ ┌ Диалоги ──┐ ┌ Диалог ──────────────┐ ┌ Ход работы ──────────────────┐  │
│ │ ● текущий │ │ лента сообщений      │ │ шаг 1: read_file README.md   │  │
│ │   вчера   │ │ + поле ввода         │ │ шаг 2: ok, 12 строк, 320 мс  │  │
│ │   проект  │ │                      │ │ ошибка 429 → повтор 2/3      │  │
│ └───────────┘ └──────────────────────┘ └──────────────────────────────┘  │
│ ┌ Ответ ────────────────────────────────────────────────────────────────┐ │
│ │ …предложения…  [Копировать всё] [Объяснить]                           │ │
│ └───────────────────────────────────────────────────────────────────────┘ │
└───────────────────────────────────────────────────────────────────────────┘
```

Одна страница, без сборщика и фреймворков: `index.html` + `app.js` (ES-модули) + `app.css`. Транспорт: `GET /api/events` (SSE), `POST /api/message`, `POST /api/decision`, `GET /api/sessions`, `GET /api/keys`. Списка не хватает для `Esc`, переключения диалога и сводки панели — добавлены `POST /api/stop`, `POST /api/sessions/open`, `GET /api/summary?pane=…` (ADR-0024).

### 10.2. DOM-скелет (обязательный)

```html
<a class="skip" href="#prompt">Перейти к полю ввода</a>
<header role="banner">
  <p id="conn" role="status" aria-live="off">Готов</p>
</header>
<nav id="sessions" aria-labelledby="h-sessions" tabindex="0">
  <h2 id="h-sessions">Диалоги</h2>
  <ul role="list"><li><a href="#s1" aria-current="true">Текущий · сегодня</a></li></ul>
</nav>
<main id="dialog" aria-labelledby="h-dialog" tabindex="0">
  <h2 id="h-dialog">Диалог</h2>
  <ol id="messages" role="log" aria-live="off" aria-relevant="additions"></ol>
  <form>
    <label for="prompt">Сообщение</label>
    <textarea id="prompt" aria-describedby="hint" rows="3"></textarea>
    <p id="hint">Отправить — Control плюс Enter. Остановить — Escape.</p>
    <button type="submit">Отправить</button>
  </form>
</main>
<section id="trace" aria-labelledby="h-trace" tabindex="0">
  <h2 id="h-trace">Ход работы</h2>
  <ol role="log" aria-live="off" aria-relevant="additions"></ol>
</section>
<section id="answer" aria-labelledby="h-answer" tabindex="0">
  <h2 id="h-answer">Ответ</h2>
  <ol aria-live="off" aria-relevant="additions"></ol>
</section>
<p id="announcer" role="status" aria-live="polite" class="sr-only"></p>
<p id="alerts" role="alert" aria-live="assertive" class="sr-only"></p>
```

### 10.3. ARIA-контракт

1. **Один говорящий регион на содержимое.** `aria-live="polite"` ставится только на выбранную панель (`F7`); у остальных — `off`. Переключение меняет атрибуты, а не DOM-структуру. Служебные `#announcer` (polite) и `#alerts` (assertive) живыми регионами содержимого не считаются — их тексты не пересекаются с панельными (ADR-0024, п. 2).
2. `#announcer` (polite) — сводки панелей, статусы; `#alerts` (assertive) — только подтверждения и ошибки.
3. Стрим: каждое предложение — отдельный `<li>`; никакой мутации текста внутри `<li>` после вставки (`aria-relevant="additions"`).
4. `aria-busy="true"` на `#answer` во время генерации; снимается в `done`.
5. Фокус не переносится автоматически при стриме. После отправки фокус остаётся в поле ввода; `Esc` возвращает фокус в поле.
6. При фокусе на панели (`focusin`) — сводка в `#announcer` («Панель Ход работы. Двенадцать шагов, две ошибки.»), содержимое не переозвучивается.
7. Заголовки панелей — настоящие `<h2>`; панели достижимы `Tab` (у каждой `tabindex="0"`, далее внутренние ссылки/кнопки).
8. Ничего не скрывается через `display:none` для интерактивных элементов и не «озвучивается» через `aria-label` вместо текста.
9. `prefers-reduced-motion` → без плавной прокрутки; автоскролл отключается, если пользователь ушёл выше (`scrollTop` не на дне).
10. Контраст текста ≥ 4.5:1, фокус — `:focus-visible { outline: 3px solid }`, масштаб до 200 % без горизонтального скролла, шрифт ≥ 16 px, `font-scale` из конфига.

### 10.4. Состояния и озвучка

| Момент | Визуально | Речь |
|---|---|---|
| отправка | `#conn` = «Генерирую…», `aria-busy` | `Отправляю запрос.` (low) |
| стрим | `<li>` предложения в `#answer` | предложения в очередь (если источник = Ответ) |
| инструмент | карточка шага в `#trace` | только `detailed` |
| `reasoning` от провайдера | абзац в `#trace` с пометкой «источник: провайдер» | **никогда** |
| подтверждение | диалог внутри `#dialog`, `role="alertdialog"`, фокус на «Да» | urgent-фраза + «Да, нет или объясни» |
| готово | `#conn` = «Готов», `aria-busy` снят | `Ответ готов. N предложений.` |
| ошибка | баннер в `#dialog` + `#alerts` | `spoken` из события |
| отмена | метка «остановлено» | `Остановлено.` |

`role="alertdialog"` обязателен `aria-modal="true"` + ловушка фокуса + возврат фокуса в поле ввода после решения.

---

## 11. CLI (line-mode)

Требования:

- Никакого alternate screen, никаких перерисовок, только append-only вывод в stdout.
- Печать порциями по предложениям (не по токенам), чтобы скринридер терминала успевал читать.
- Приглашение: `Вы: ` (без цвета/рамок), ответ: `Ассистент: `.
- Ошибки — отдельной строкой, начиная со слова `Ошибка:`, затем человеческое объяснение и следующее действие.
- Стрим выводится и озвучивается в CLI **только** если `speech.source != "sr"`; при `sr` — рассчитываем на терминал и не дублируем.
- `readline`/`prompt_toolkit` в режиме без ANSI-украшений; история — `~/.local/state/chernysh/history` (без секретов).
- `NO_COLOR` **и** `FORCE_COLOR=0` означают «без ANSI» (в CI `typer` сам включает «терминал» — `FORCE_TERMINAL` обнуляется при импорте, ADR-0026). Для `rich` сам факт
  `FORCE_COLOR` — разрешение красить (значение он не читает), а раскрашенная
  таблица справки на 80 колонках теряет имена опций: скринридер читал бы список
  флагов не полный. Поэтому переменная нормализуется до разбора аргументов — в
  `main()` и в `Chat`, тест `test_help_under_force_color_zero_lists_every_flag`.

---

## 12. TUI

- Textual-сетка, те же 4 панели, `F6`/`Alt+1..4`.
- Профиль `reader-safe` (по умолчанию, если `speech.source == "sr"`): без full-screen обновлений (alt-screen выключен), панели выводятся линейно с префиксами `[Диалог]`, `[Ход работы]`, `[Ответ]`, перерисовывается только нижняя строка статуса.
- Профиль `visual`: полноэкранный дашборд, автообновление, для зрячих.
- Никакой зависимости TUI от web-кода.

---

## 13. Приёмка (обязательная, по фазам)

Протокол П-1 (13 шагов, выполняется на NVDA/Firefox и Orca/Firefox, плюс CLI в Windows Terminal и GNOME Terminal):

1. Первый запуск без конфига → озвученная подсказка, ввод ключа без эха.
2. Вопрос → ответ читается от начала до конца без вмешательства.
3. `F2` повторяет последнее предложение; `Esc` посреди стрима останавливает речь и запрос.
4. `F7` переключает источник озвучки; две панели не говорят одновременно.
5. `Alt+1…4` переводят фокус; при переходе звучит сводка панели.
6. Запрос с инструментом: подтверждение читается полностью, «объясни» даёт детали, «нет» отменяет.
7. Ошибка сети (отключить сеть) озвучивается человеческой фразой, после восстановления сети запрос повторяется.
8. Истёкший токен (подменить `expires_at`) обновляется незаметно, без потери сообщения.
9. Экспорт в `.txt` → открывается, читается скринридером, не содержит секретов.
10. Перезапуск → история диалога на месте, курсор в поле ввода при старте.
11. Масштаб 200 % и high-contrast тема: ничего не обрезается, фокус видим.
12. Полный проход только клавиатурой: ни одного клика мышью.
13. `F4` → выбор локального OpenAI-совместимого профиля (Ollama/LM Studio) → диалог продолжается на нём, история и экспорт не ломаются, причины деградации (если есть) озвучены.

Критерии: все 13 шагов пройдены на обеих ОС; лог речи (`speech.log`) совпадает с ожидаемыми golden-строками; axe-core: 0 critical/serious.

Дополнительно (не блокирует v1): тест с двумя незрячими пользователями, протокол и замечания — в `docs/ux/`.

---

## 14. Тесты и CI

- `pytest`: парсер SSE GigaChat v1/v2 и OpenAI на фикстурах, refresh токена (таймер подменяется), маппинг ошибок, sandbox путей, подтверждения, chunker (табличные кейсы: сокращения, десятичные, код-блоки, длинные строки).
- Отдельные тесты OpenAI-адаптера: `delta.content = null`, `tool_calls` фрагментами по нескольким чанкам (id/name/arguments), `[DONE]` без `usage`, `reasoning_content`, сервер вернул целый JSON вместо SSE, `400 “tools not supported”` → деградация в режим диалога без повторного падения.
- Контракт: один и тот же сценарий агента гоняется на двух фейковых провайдерах (GigaChat и OpenAI) и даёт одинаковую последовательность `Event`.
- Speech-golden: бэкенд `log`, сравнение произносимых строк с эталоном (включая отсутствие `**`/`|`).
- Web: Playwright + `@axe-core/playwright` (0 critical/serious), проверка `aria-live`-политики (ровно один live-регион), `F6`/`Alt+*`.
- CI: матрица `windows-latest`, `ubuntu-latest`; `ruff`, `mypy core a11y`, `pytest`, axe; сборка PyInstaller smoke (`--version`, `doctor`).
- Ручной чек-лист П-1 — в PR-шаблоне как обязательные галочки.

---

## 15. Поставка

- Windows: `chernysh-setup.exe` (Inno Setup), ярлыки «Chernysh (чат)» и «Chernysh (окно)», `[Tasks]` с автозапуском по желанию; portable zip.
- Linux: AppImage + `.deb`; `.desktop` с `Terminal=true` для `chat` и `Exec=chernysh web --open` для окна; `Categories=Utility;Accessibility;`.
- В дистрибутив включается CA-бандл Минцифры и лицензии зависимостей.
- Обновления: ручная проверка `chernysh doctor --updates` (без автоапдейтера в v1).
- Документация: `README.md` (установка, 10 строк для старта), `docs/keys.md` (карта клавиш), `docs/speech.md` (как включить/выключить озвучку), аудио-инструкция — Ф6.

---

## 16. План работ и Definition of Done

DoD задачи (все пункты обязательны): код + типы + тесты на новую логику + golden-строка (если есть речь) + ручная проверка П-1 для UI-задач + обновление `docs/`.

| Фаза | Объём | DoD |
|---|---|---|
| **Ф0** Скелет (3–4 дня) | uv-проект, `config`, `doctor`, `LLMProvider`, GigaChat (OAuth+refresh, SSE v1/v2), OpenAI-совместимый адаптер, проба возможностей, `chernysh ask` | `doctor` зелёный на Win и Linux; стрим печатается целиком; `401` → refresh → ответ; `Esc` отменяет; `ask --provider local` даёт ответ от мок-сервера OpenAI
| **Ф1** Line-mode + речь (5–7 дней) | `events`, `announce` (log/sapi/speechd/nvda), `chunker`, команды, история, экспорт | П-1 шаги 1–4, 8–10 пройдены; golden-тесты речи зелёные |
| **Ф2** Инструменты (5–7 дней) | 7 инструментов §7, sandbox, подтверждения, spoken diff | П-1 шаг 6; попытка выйти за `sandbox_root` отклонена; shell без подтверждения невозможен |
| **Ф3** Web GUI (6–8 дней) | 4 панели, SSE, `F6`/`Alt+*`, `F4`, `F7`, ARIA-контракт, axe в CI | П-1 полностью (13/13) на NVDA и Orca; axe 0 critical/serious. Начата: каркас, маршруты, DOM-скелет, SSE — `docs/plan-f3.md` |
| **Ф4** Ход работы + `F9` (3–4 дня) | трейс, сводки панелей, `explain`, экспорт с трейсом | В `#trace` видны все шаги и ошибки; сводка совпадает с числом шагов |
| **Ф5** Голос (7–10 дней, вне v1) | PTT, VAD, ASR, TTS, barge-in | Работа без клавиатуры; речь замолкает по нажатию |
| **Ф6** Поставка/приёмка (5–7 дней) | инсталляторы, документация, тесты с пользователями | Установка «вслепую» по инструкции; два пользователя прошли сценарии |

Порядок строгий: Ф2 не начинается, пока не принята Ф1; Ф3 — пока не принята Ф2.

---

## 17. Правила для исполнителя

1. Начинать с Ф0 и не расширять объём: сначала работающий `ask`, потом всё остальное.
2. Не добавлять зависимость без ADR (обоснование: вес, лицензия, поддержка Windows/Linux).
3. Никаких `print()` в `core/`; вывод — только через события.
4. Никакой блокирующий I/O в async-коде; файлы и sqlite — в `asyncio.to_thread`.
5. Все пользовательские строки — через `i18n`; в коде не должно остаться русских литералов UI.
6. Каждая ошибка, которую увидит пользователь, обязана иметь `spoken`-вариант без технического мусора.
7. Веб-слой: только семантический HTML; правило «сначала скринридер, потом красота». Никаких `div`-кнопок, `aria-label` вместо подписи, `tabindex` > 0.
8. TUI и CLI не должны содержать копию логики агента — только отображение.
9. Не «улучшать» спецификацию: расхождение с реальным API — в §19 и ADR, а не в
   перекройке чужого текста. Не коммитить секреты, `api.yml` (собственность Сбер,
   ADR-0017), `speech.log` и `data.db`.
10. Коммиты: `feat(scope): …`, `fix(scope): …`, `docs: …`, `test: …`; один коммит — одна проверяемая мысль.
11. При расхождении реального API со спецификацией — фиксировать в `docs/adr/` и в §19, не подгонять ТЗ молча.
12. Ядро не содержит ветвлений по имени провайдера (`if provider == ...`): всё различие — в адаптере и `Capabilities`. Каждый адаптер проходит один и тот же контрактный тест (§14).

---

## 18. Риски

| Риск | Смягчение |
|---|---|
| TUI конфликтует со скринридером | line-mode основной; `reader-safe` профиль без alt-screen |
| CA Минцифры отсутствует у пользователя | бандл в поставке + автопоиск + понятная ошибка в `doctor` |
| Два канала речи (Orca + speechd) | один бэкенд по умолчанию, `speech.source`, запрет TTS при `sr` |
| Модель отвечает Markdown, речь «запинается» | системный промпт + `speakable.py` + тест golden на отсутствие `**` и `\|` |
| Долгий ответ переполняет live-регион | чанкинг по предложениям, `aria-relevant=additions`, `aria-busy` |
| Лимиты/стоимость | `update_interval`, кэш system-промпта, `/tokens/count` перед большими вставками, баланс в статус-баре |
| Инструменты опасны | sandbox, подтверждения, таймауты, маскирование секретов |
| Локальная модель не тянет tools/JSON | проба возможностей, озвученная деградация (§4.4), роли/промпт под модель |
| OpenAI-сервер нарушает спеку (нет `[DONE]`, рвёт чанки) | терпимый парсер, тесты на фикстурах, таймаут «тишины» 30 с → завершение по `finish_reason` |
| Утечка данных в облачный провайдер | явное указание провайдера в статус-баре и в каждом экспорте; локальный профиль — по умолчанию для sandbox-инструментов |

---

## 19. Открытые вопросы (проверить эмпирически, до соответствующей фазы)

### Закрыто в Ф0 (замеры и разбор `api.yml` — подробности в `docs/adr/`)

- **11. TLS к GigaChat без бандла невозможен** (ADR-0004). Замер 2026-12-02,
  Windows 11 x64: `api.giga.chat:443` — `unable to get local issuer certificate`
  и в системном хранилище, и в certifi; `ngw.devices.sberbank.ru:9443` —
  `self-signed certificate in certificate chain`. Вывод: `verify=<ca_bundle>`
  обязательно для `kind = "gigachat"`; `doctor` краснеет по CA только для такого
  профиля, с локальным остаётся зелёным.
- **12. Порт 9443 — только у хоста авторизации.** `api.giga.chat:9443` отвечает
  `ConnectionRefusedError`, API живёт на 443 (`https://api.giga.chat/v1`,
  подтверждает §4.1).
- **13. `update_interval` — секунды, а не миллисекунды** (ADR-0003, правка §4.2
  в этом же коммите). Расположение поля различается: v1 — верхний уровень,
  v2 — `model_options`.
- **14. `expires_at` в `api.yml` противоречив** (ADR-0001): секунды в примере
  `/oauth`, миллисекунды в схеме `Token`. Решено нормализацией по величине.
- **15. Аргументы функций у GigaChat — объект, а не строка JSON** (ADR-0005,
  `FunctionCallArgsRequest`, строка 2685): у OpenAI `delta.tool_calls[].function.arguments`
  — строка, приходящая фрагментами. Идентификаторы тоже разные:
  `functions_state_id`/`tool_state_id` против `tool_calls[].id`.
- **16. `usage` в v2 встречается в обоих наборах ключей**: `prompt_tokens/
  completion_tokens` (пример потока, строка 1454) и `input_tokens/output_tokens`
  (схема `ChatCompletionV2Response`, строка 2961). Адаптер читает оба.
- **17. Причин завершения больше, чем в §3**: `function_call`,
  `function_call_error`, `blacklist`, `request_blacklist`, `request_whitelist`,
  `request_filter`, `response_blacklist` (строки 2035, 2961). Нормализация —
  таблица `FINISH_MAP`: `function_call → tool_calls`, цензурное → `content_filter`,
  `function_call_error → error`; незнакомая причина не роняет стрим (§18).

### Закрыто в Ф1 (речь и line-mode — подробности в `docs/adr/0007`…`docs/adr/0012`)

- **18. Строки речи в §3 и §8.2 расходятся** (ADR-0010): `approval_result` в §3
  речи не имеет вовсе, а §8.2 требует `Действие отменено.`; сводка панели в §3 —
  событие фокуса, в §8.2 — реплика. Решено в пользу §8.2: панель и речь
  строятся из одного события, таблица §3 дополнена этой строкой.
- **19. `low` требует тишины, а не просто «не прерывать»** (§8 правило 1):
  очередь выжидает `LOW_IDLE_S = 0.7` с тишины, иначе шаг и статус
  отбрасываются. На детальном треке иначе очередь растёт быстрее, чем произносится, и
  пользователь слушает вчерашний шаг.
- **20. Формат `speech.log`** — `ГГГГ-ММ-ДДTЧЧ:ММ:СС.мммZ флаг текст`, флаги `!`
  (barge-in) и `-` (сброс по `Esc`). §13 требует сверять журнал с golden-строками,
  но формат не задан; без флага приёмка не отличает прерванную реплику от обычной.
- **21. Речь не требует зависимостей** (ADR-0007): NVDA — `ctypes` и
  `nvdaControllerClient64.dll` из каталога NVDA, SAPI — `comtypes`, speechd —
  `libspeechd.so.2`; всё поднимается лениво, без extra `speech` бэкенд просто
  недоступен, а очередь падает в журнал.
  Поправка по замеру 2026-12-04 (NVDA 2026.1.1, Windows 11): в каталоге
  установки библиотеки контроллера **нет** — её берёт отдельно разработчик
  приложения, а не пользователь. Значит, отсутствие `nvda`-канала не означает,
  что диктора нет: «NVDA читает терминал» (§11) работает всегда. Разделение
  «диктор есть» / «канал `speakText` есть» — ADR-0018.
- **22. `Enter` в web не отправляет сообщение** (ADR-0009): в `textarea` он
  переводит строку, поэтому отправка — `Ctrl+Enter` (как в §9), а карта клавиш
  генерируется из одного источника — `a11y/keys.py` → `docs/keys.md`.
- **23. `speech.source` в §5 и «источник озвучки» в §9 — разные вещи** (ADR-0011):
  первое — канал (`sr|tts|off`), второе — содержимое (`ответ|ход работы|выкл`).
  В конфиге остался канал, содержимое — состояние `Announcer` (его крутят `F7` и
  `/speak answer|trace`); для канала добавлено поле `speech.backend` и флаг
  `--speech-backend`, которые §8 обещал, а §5 не перечислял.
- **24. Строки `Речь:` и `История:` в `doctor`** (ТЗ §5 требует их с Ф0): в Ф0
  остались незадействованные ключи `doctor.speech_note`/`doctor.storage_note`, и
  отчёт молчал о канале речи и о sqlite. Теперь `doctor` проверяет бэкенд через
  `pick_backend` (краснеет только `tts` без канала) и открывает `data.db` ради
  схемы и числа записей. При `sr` строка не верит конфигу, а опрашивает диктор
  (`announce.screen_reader()`: NVDA → speechd, без единого звука; NVDA ищется и
  по процессу, без клиентской DLL — ADR-0018): «читает экран: NVDA», «читает
  экран: NVDA; речь через NVDA недоступна — nvdaControllerClient64.dll не
  найдена» (красным), либо «диктор не найден». Во втором и третьем случаях речи
  при `sr` не будет, и пользователю скринридера надо это сказать, а не обещать
  гром.


### Закрыто в Ф2 (инструменты — подробности в `docs/adr/0013`…`docs/adr/0016`)

- **25. Инструментов в §7 семь, а в §16 шесть.** Закрыто так: сделаны все семь,
  `web_fetch` — последним шагом Ф2 (`core/tools/webfetch.py`). SSRF-границы
  (localhost, private IP, «только текст») живут в отдельном модуле `Guard`, а не в
  песочнице: путь и адрес — разные оси, и редирект наружу проверяется заново на
  каждом переходе. Не закрытый осознанно риск — DNS rebinding; обоснование и
  замер — ADR-0016. Матрица политик — `docs/tools.md`, §16 исправлен на семь.
- **26. `agent.approve = "never"` (§5) против «run_shell — всегда» (§7, §16).**
  Приоритет у §7 и §16: `never` снимает вопросы только с файловых операций,
  `run_shell` спрашивает при любом режиме и после `/allow run_shell` (отказ
  с фразой `chat.tool_shell_locked`).
- **27. §8 п. 4 («числа до 20 словами») против golden-строки §8.2** (ADR-0015):
  в строке подтверждения счётчик цифрами — таблица §8.2 проверяется буквально и
  является пунктом приёмки; правило п. 4 действует для фраз, которые ядро
  собирает из событий. Разделение делает `i18n` (`spell=False`).
- **28. Симлинки на Windows без режима разработчика.** Замер 2026-12-04,
  Windows 11 x64: `os.symlink(dir)` → `OSError` (winerror 1314, «клиент не имеет
  прав»), `_winapi.CreateJunction` succeeds. Проверка «ссылка наружу остаётся
  снаружи» делается junction'ом и не зависит от прав (ADR-0014).
- **29. Цена пробы §4.4 измерена.** Первый ход чата с инструментами стоит три
  запроса модели (два пробных — инструменты и JSON-схема — плюс основной),
  второй ход — один: результат лежит в `settings` сутки (ADR-0012). Поэтому
  проба не запускается, когда решать нечего: без подключённых инструментов
  (`chernysh ask` по умолчанию) запросов на пробу нет вовсе (ADR-0013).
- **30. Подтверждения живут не в `base.py`.** Механика (`ApprovalDraft`,
  `Decision`, таймаут 120 с, «объясни» не больше трёх раз, матрица
  `agent.approve`) вынесена в `core/tools/runtime.py`: в `base.py` она потянула
  бы речь и ввод, а `core` не знает фронтендов (§2). Дерево §2 дополнено этим
  файлом — оно описывает слои ответственности, а не запрет на модули.

### Закрыто на живой машине при приёмке (2026-12-04, NVDA 2026.1.1, Windows 11)

- **31. «Диктор есть» и «канал речи есть» — разные вещи** (ADR-0018):
  `nvdaControllerClient64.dll` не входит в установщик NVDA, поэтому `screen_reader()`
  терял диктор, который прямо сейчас читает терминал, и `doctor` врал «диктор не
  найден». NVDA ищется по процессу (`nvda.exe`, `ctypes` Toolhelp32, без звука и без
  новой зависимости), а каталог установки берётся из `InstallDir` (`DisplayIcon`
  ведёт в `images\\`, один шаг вверх давал несуществующий путь). Строка `doctor`
  различает три состояния (§5).
- **32. `FORCE_COLOR=0`** (§11): `rich` смотрит на наличие переменной, а не на
  значение, и считал это разрешением красить; раскрашенная таблица `--help` в 80
  колонок теряла имена опций. Нормализация — `quiet_color_env()` в `main()` и в
  `Chat`, тесты больше не зависят от терминала (`fixed_terminal` в `conftest`).
- **33. Текст спецификации GigaChat в репозитории** (ADR-0017): `api.yml` —
  собственность Сбер, при публикации репозитория он должен был уйти из истории;
  убран, карта нужных мест осталась в приложении A.
- **34. История ввода роняла чат на `Enter`**: каталог `state/` не создавался,
  `prompt_toolkit` бросал `FileNotFoundError` в потоке событий и предлагал «Press
  ENTER to continue…» — для скринридера тупик (строка введена, ответа нет).
  `file_history()` создаёт каталог и подажает ошибку записи: нет прав — стрелка
  вверх пропадает, чат живёт (§11, §17.3).
- **35. TLS GigaChat показывался как «нет связи»**: первый запрос с живым ключом
  даёт `httpx.ConnectError` с причиной `ssl.SSLCertVerificationError: self-signed
  certificate in certificate chain` — корня Минцифры в хранилище Python нет (§18).
  Озвучка вела чистить сеть, а надо ставить бандл. Теперь отдельный код `cert`,
  ноль повторов и фраза с действием (ADR-0019, §4.5).
- **36. Живой v2 отдаёт текст не там, где пример в спеке**: `messages[].content[].text`
  вместо `choices[].delta.content`, из-за чего при HTTP 200 пользователь слышал
  «Модель не вернула текста» (ADR-0020). Парсер читает обе формы; `content` в
  запросе остаётся массивом (строка → `400`).
- **37. `POST /tokens/count` на тарифе PERS отвечает `403` от nginx** (HTML, не JSON
  провайдера): счётчик токенов — вспомогательный (§6.1.1), поэтому отказ больше не
  роняет ход: агент уходит на оценку `len//4` (§4.3) и перестаёт звать счётчик до
  конца диалога (ADR-0020).
- **38. Второй круг инструментов живьём не проходил**: GigaChat принимает результат
  функции только как валидный JSON (`422 invalid function result … JSON parse error`
  на текст, в v1 — `400`), а `PROTOCOL_FALLBACK_STATUSES` (§4.2) съедал этот 422 как
  «v2 не подходит» и пользователь слышал «Модель недоступна. Выберите другую».
  Результат оборачивается `{"text": …}`, `arguments` возвращается объектом, фолбэк
  больше не применяется к запросу с начатым кругом (ADR-0021).
- **40. Сервисные эндпоинты на тарифе PERS молчат**: `POST /tokens/count` и
  `GET /balance` отвечают `403` HTML-страницей от nginx при живом токене и работающих
  `/v1/models` и чате (`X-Client-Id`/`X-Session-Id` не меняют ничего). Это состояние
  тарифа, а не ошибка сети: `done`-контракт и деградация счётчика уже описаны
  (ADR-0020), а строка `Баланс` в `doctor` больше не переиспользует фразу про доступ
  к модели — у неё своя (`doctor.balance_unavailable`, ADR-0025).

- **39. Отказ песочницы вешал терминал**: «все результаты validation» считались
  бессмысленным кругом, цикл выходил без `done`, `_print_stream` оставался ждать его
  вечно — ввод пропадал, `Esc` и `/quit` не работали. Отказ теперь возвращается модели
  (она объясняет его человеку), `done` досылается на всех выходах цикла, обрыв SSE без
  `finish_reason` закрывается адаптером, а чат ждёт печать не дольше `PRINT_DRAIN_S`
  (ADR-0022; инвариант §11: терминал не замирает ни при каком внутреннем нарушении).
- **41. CI красил и резал справку**: `typer` ставит `FORCE_TERMINAL = True` при
  `GITHUB_ACTIONS`/`FORCE_COLOR`/`PY_COLORS`, и в результате в `--help` не
  оставалось имён опций (замер: с форсом `--port` отсутствует, 2695 байт с ANSI;
  с автоопределением — на месте, 1761 байт без ANSI). Автоопределение возвращаем
  при импорте, CI ничем не «подкручиваем» (ADR-0026).


1. Какие модели реально принимают аудио-вложения (`modalities` в `/models`) — влияет на Ф5 и на выбор ASR.
2. `flags: ["execution_steps"]` в v2: что возвращает; можно ли строить `#trace` из ответа сервера вместо собственного трейса.
3. `update_interval` в v2 — подтвердить поведение на реальном стриме (в схеме присутствует, строка 2808).
4. Точные лимиты: размер файла, число сообщений, `429`-политика на тарифе `PERS`.
5. SaluteSpeech (вне `api.yml`): scope и эндпоинты для ASR/TTS — только если Ф5 пойдёт через облако.
6. Обязателен ли массив `content` в v2 для всех моделей или допустима строка (совместимость v1↔v2). Замер 2026-12-04: на `GigaChat-2` строка в запросе
   отвергается (`400`), ответ приходит `[{text}]` (ADR-0020) — но это одна модель
   и один тариф, матрицу «модель × форма» надо снять на GigaChat-3 и на локальных
   серверах.
7. Какие локальные рантаймы и версии тестируем в v1: Ollama, LM Studio, llama.cpp server, vLLM — зафиксировать матрицу после Ф0 (влияет на пробы возможностей).
8. Разнообразие `reasoning_content`: `delta.reasoning_content` (vLLM/DeepSeek) vs `delta.reasoning` (Ollama) — подтвердить на реальных серверах, добавить в адаптер оба ключа.
9. `max_tokens` vs `max_completion_tokens` у разных OpenAI-совместимых серверов — зафиксировать фолбэк-правило (§4.3).
10. Нужен ли в v1 стриминговый `tool_calls` у локальных моделей (некоторые отдают вызов только целиком, без `finish_reason=tool_calls`).
11. `User-Agent` для `web_fetch`: сейчас `chernysh/<версия>`, и Википедия отвечает
    на него `403` (замер в ADR-0016). Менять ли на браузерноподобный — это
    решение о приватности, принять в Ф3 вместе с веб-панелью.

---

## Приложение A. Карта спецификации GigaChat (провайдер GigaChat)

Номера строк относятся к официальному файлу `api.yml` (OpenAPI 3.1.1). В
репозитории его нет — текст спецификации принадлежит Сбер (ADR-0017); нужна
сверка — скачайте спецификацию с портала разработчиков и положите в корень как
`api.yml` (файл в `.gitignore`). Карта оставлена, потому что на неё ссылаются
§4, §19 и ADR-0001…0005; после обновления спецификации номера строк поплывут —
ориентируйтесь на названия разделов.

| Строка | Содержимое |
|---|---|
| 1–65 | `info`, инструкция по токену, `scope` |
| 66–67 | `servers: https://api.giga.chat/v1` |
| 256 | `/oauth` |
| 352 / 424 | `/tokens/count`, `/balance` |
| 494 / 920 | `/models`, `/models/{model}` |
| 564 / 620 / 760 / 819 / 856 | `/files` (GET список, POST загрузка `purpose`), `/files/{file}`, `/files/{file_id}/content`, `/files/{file}/delete` (POST) |
| 954 | `/v1/chat/completions` (op-server `https://api.giga.chat`) |
| 1122 / 1170 / 1247 / 1343 | `/ai/check`, `/embeddings`, `/batches`, `/functions/validate` |
| 1454 | `/v2/chat/completions` (tools, tool_config, model_options, SSE v2) |
| 2035 | `ChatCompletionStream` (v1 SSE) |
| 2071 | `Chat` (v1 request) |
| 2735 | `ChatCompletionV2Request` |
| 2808 / 2856 | v2 `update_interval`, `stream` |
| 2961 | `ChatCompletionV2Response` |
| 3031 / 3106 | `Message`, `MessageResponse` |

## Приложение B. Глоссарий

- **Провайдер** — адаптер протокола: `gigachat` (нативный) или `openai` (любой OpenAI-совместимый). Профиль — именованная конфигурация провайдера (`gigachat`, `local`, `openrouter`).
- **Возможности (Capabilities)** — набор флагов провайдера/модели (`stream`, `tools`, `json_schema`, `reasoning`…), определяемый пробой и определяющий режим работы агента.
- **Харнес** — обвязка вокруг модели: цикл, инструменты, история, интерфейс.
- **Панель** — область GUI с собственным заголовком и фокусом (Диалоги, Диалог, Ход работы, Ответ).
- **Источник озвучки** — панель, чьи изменения попадают в речь (`F7`).
- **reader-safe** — режим TUI без полноэкранных перерисовок.
- **Golden-строка** — эталонный текст, который обязан быть произнесён дословно.
