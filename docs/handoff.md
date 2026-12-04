# Перехват состояния — 2026-12-04

Документ нужен, чтобы работу можно было продолжить в новой сессии pi (или на
другой машине) без чтения истории чата. Не часть поставки; обновляется в конце
каждого крупного подхода.

## Сессия pi

Рабочая сессия `01a23af2-9474-76df-8811-681e5cebadf2` (начата 2026-12-03 в
`D:\PROJECT`) была потеряна: от неё остался только HTML-экспорт, а `/resume` её
не показывал, потому что в шапке экспорта `cwd` — `D:\PROJECT`, а не папка
репозитория (pi группирует сессии по каталогу).

Восстановлена вручную: из `<script id="session-data">` разобран base64 → JSON
(3990 записей, цепочка `id`/`parentId` целая), записан JSONL и поправлен `cwd`:

```
%USERPROFILE%\.pi\agent\sessions\--D--Project-chernysh--\
    2026-12-03T08-08-25-974Z_01a23af2-9474-76df-8811-681e5cebadf2.jsonl
```

Возобновить: `pi --session 01a23af2` (или `/resume`, Tab — чужие каталоги).
⚠️ Контекст — ~2,5 млн токенов (3979 сообщений без компакции), первым делом
`/compact`. Смысл истории перенесён сюда и в `docs/adr/`, так что продолжать
можно и с нуля.

## Окружение этой машины

`uv` лежал вне PATH (pip поставил его в `%APPDATA%\Python\Python312\Scripts`);
эта строка добавлена в **пользовательский** PATH, поэтому команды README
(`uv run …`) работают в новом окне терминала. В уже открытом:
`$env:Path += ";$env:APPDATA\Python\Python312\Scripts"` (PowerShell) или вообще без
uv — `.\.venv\Scripts\chernysh.exe doctor`.

`.venv` был собран на другой машине (`home = C:\Users\shkol\...`) и не запускался;
пересобран тем же `uv 0.13.12`, что выводил `uv.lock`:

```powershell
uv sync --frozen
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts
uv run mypy
uv run pytest -q          # 821 зелёный, ~30 с
uv run chernysh doctor
```

`doctor` возвращает код 1, если хоть одна строка красная, — на этой машине так и
есть: ключа провайдера нет (`chernysh config set-key --profile gigachat`).

Отдельно: `FORCE_COLOR=0` в окружении (частое дело в CI) заставлял `rich` красить
справку, и три теста на текст `--help` падали, а не столько тест, сколько
пользователь терял имена флагов в узком окне. Нормализация — в `quiet_color_env()`
(`frontends/cli.py`), вызывается из `main()` и из `Chat`; тесты больше не зависят
от терминала (автофикстура `fixed_terminal` в `tests/conftest.py`).

## Состояние фаз

| Фаза | Статус |
|---|---|
| Ф0 скелет | сделано (`docs/plan-f1.md`, ADR-0001…0006) |
| Ф1 line-mode + речь | сделано, П‑1 1–4, 8–10 — `docs/acceptance-p1-f1.md` |
| **Ф2 инструменты** | **сделана целиком: все семь инструментов §7** — `docs/plan-f2.md` |
| Ф3 web GUI | не начата (ТЗ §10, §13; порядок строгий — нужна приёмка Ф2) |
| Ф4 ход работы + `F9`, TUI | не начата (§12) |

Отправлено в SourceCraft: Ф0…Ф2 до `09060fc` — это **старая** история, до
переписи и до `web_fetch`; актуальное состояние — в GitHub (см. «Публикация»).

## Публикация

| Точка | Состояние |
|---|---|
| GitHub `tuxrider/chernysh` | public, создан и запушен на переписанной истории без `api.yml` (50+ коммитов, 253 файла) |
| SourceCraft `kostjq/chernysh` | public, `main` и тег `v0.1-f1` перезаписаны force-push'ом на ту же историю, что и GitHub |

История **переписана** `git filter-repo` (`--path api.yml --invert-paths`), чтобы
текст спецификации Сбер не светился ни в одном коммите (ADR-0017). Из-за этого
номера коммитов изменились заново; сверка — `docs/plan-f1.md`. Запасная копия
старой истории: `/tmp/chernysh-git-backup-1796395215` (только до переписи).

Пуш в SourceCraft идёт токеном из MCP-конфига (`~/.pi/agent/mcp.json`, заголовок
`Authorization`): git принимает его как пароль, логин — `constantine-litvinenko`.
Временный credential-store (`%TEMP%\sc-git-cred`) пишется **с LF**, иначе git не
разбирает строку и просит учётные данные; после пуша файл удаляется. В конфиге
репозитория токена нет — он передаётся через `-c credential.helper=`. Пример:

```powershell
git -c credential.helper= -c "credential.helper=store --file=$env:TEMP\sc-git-cred" `
    push --force https://git.sourcecraft.dev/kostjq/chernysh.git main v0.1-f1
```

Старые объекты (с `api.yml`) на форке могут оставаться до его housekeeping: сами
рефы указывают уже на чистую историю, но прямой запрос старого SHA теоретически
возможен, пока SourceCraft не соберёт мусор.

## Прогон против живого GigaChat (2026-12-04)

Сертификат: **`Russian Trusted Root CA`** (C=RU, O=The Ministry of Digital
Development and Communications), срок 2022-03-01 → 2032-02-27. Он найден не
«по гуглу», а по AIA самой цепочки: `api.giga.chat` отдаёт лист и
`Russian Trusted Sub CA` (выдан Root’ом, serial 1005, срок 2024-07-15 →
2029-07-19), а в его `caIssuers` лежат два официальных пункта выдачи НУЦ:

```
http://nuc-cdp.digital.gov.ru/cdp/rootca_ssl_rsa2022.crt
http://nuc-cdp.voskhod.ru/cdp/rootca_ssl_rsa2022.crt
```

Файл (PEM, 2088 байт, самозавершённый: SKI == AKI `E1:D1:81:E5:…:2C:87`),
SHA-256:

```
936a43fea6e8e525bcc0f81acd9c3d21b4fc4b9b68acea7906d698005afc6504
```

Проверено, а не скачано на веру: `openssl verify -CAfile root -untrusted subca leaf`
→ OK и для `api.giga.chat:443`, и для `ngw.devices.sberbank.ru:9443`. Лежит в
`packaging/certs/russian_trusted_root_ca.pem`, в `.gitignore` (якорь доверия в
репозиторий не кладётся). После этого `doctor`: `CA-бандл … — в комплекте пакета`,
`Токен: получен, истекает через 1799 секунд`.

Что пришлось починить по ходу (ADR-0020):

* живой v2 кладёт текст в верхний `messages[].content[].text`, а не в
  `choices[].delta` — при HTTP 200 был «Модель не вернула текста»; парсер читает
  обе формы, `*.done` не озвучивается дважды;
* `POST /tokens/count` на тарифе PERS отвечает `403` от nginx — счётчик
  вспомогательный (§6.1.1), отказ больше не роняет ход и не зовётся повторно;
* в запросе v2 `content` обязан быть массивом `[{text}]` (строка → `400`), что и
  так делал адаптер — подтверждено замером, §19.6 закрыт частично.

## Что сделано в этом подходе (седьмой инструмент)

`src/chernysh/core/tools/webfetch.py`:

* `Guard` — проверка адреса **до** соединения: схема (только http/https), локальные
  имена и суффиксы (`.localhost`, `.internal`, `.test`, …), порт, запрет
  `user:pass`, `fragment` выкидывается, затем DNS и «все адреса публичные»
  (`ipaddress.is_global`, включая IPv4-отображённые в IPv6);
* редиректы ведутся вручную, `WEB_MAX_REDIRECTS = 3`, каждый `Location` проходит
  ту же проверку — переход в `169.254.169.254` остаётся отказом;
* «только текст» = белый список типов + сэмпл байтов; HTML сворачивается
  `html.parser` (новой зависимости нет, §17.2); 200 КБ отсекаются при чтении
  потока, обрезка названа и в сводке, и в тексте для модели;
* подтверждение «при первом домене»: `confirm="new_domain"`, `remember` — хост;
  `_domain_of` в `runtime.py` переведён с `netloc` на `hostname`, иначе
  `https://host:8443` спрашивался бы заново после «да» для `https://host`;
* локальный адрес отказывает **без** вопроса (черновик подтверждения проверяет
  границу), чтобы скринридер не читал «Открыть 127.0.0.1?».

Попутно: речевой ключ `tool.webfetch` был неверным (озвучка ищет `tool.<имя>`),
исправлен на `tool.web_fetch`; проверка `test_every_default_tool_has_a_spoken_name`
вскрыла, что для `list_dir` фразы не было вовсе — добавлена. Обоснование и
незакрытый риск (DNS rebinding, выбор `User-Agent`) — `docs/adr/0016-web-fetch-ssrf.md`.

## Заметки с живой машины (NVDA, 2026-12-04)

1. **Секрет в командной строке.** `config set-key` не принимает ключ позицией —
   он спрашивает его через `getpass` без эха именно затем, чтобы секрет не попал
   в историю оболочки (`PSReadLine`/`.bash_history`) и в вывод: верная форма —
   `uv run chernysh config set-key --profile gigachat`, затем ввод. Если ключ всё
   же засветился в строке команды — его надо отозвать и перевыпустить в кабинете
   Sber, а не «исправить» в репозитории: репозиторий его не хранит никогда.
2. **CA-бандл**: `packaging/certs` — заглушка; без реального бандла
   Минцифры `doctor` красит `CA-бандл` и запросы к GigaChat могут падать по
   сертификату (ADR-0004). Для приёмки это отдельный шаг, а не баг кода.
3. **NVDA**: на NVDA 2026.1.1 библиотека `nvdaControllerClient64.dll` в каталоге
   диктора отсутствует — она не входит в установщик. `screen_reader()` теперь
   находит NVDA по процессу, и `doctor` честно говорит: диктор есть, канал речи
   через NVDA недоступен (ADR-0018, ТЗ §19 п. 31). Озвучка на этой машине идёт
   от терминала, как и обещает §11 при `speech.source = "sr"`.
4. **Что на самом деле значило «Нет связи с сервером»**: `scripts/check_tls.py`
   на этой машине даёт `unable to get local issuer certificate` (api.giga.chat:443)
   и `self-signed certificate in certificate chain` (ngw.devices.sberbank.ru:9443)
   и для системного хранилища, и для certifi. Это отказ проверки сертификата, а не
   сеть: теперь код `cert`, ноль повторов и фраза с действием (ADR-0019). Без
   бандла GigaChat не заработает вообще — это условие Ф0, а не регрессия (§18).
5. **Падение чата на Enter** (исправлено): каталог `state/` не создавался, и
   `prompt_toolkit` бросал `FileNotFoundError` в потоке событий с предложением
   «Press ENTER to continue…». `file_history()` создаёт каталог и терпит отказ
   записи (§11, §17.3).

Чем закрыть сертификат (по шагам, как требует ADR-0004 и `packaging/certs/README.md`):

```powershell
# 1. Скачать «Российский доверенный корневой» (Минцифры) в PEM и положить сюда:
copy .\russian_trusted_root_ca.pem packaging\certs\
# 2. Зафиксировать происхождение и отпечаток (это часть Ф6, не опция):
sha256sum packaging/certs/russian_trusted_root_ca.pem
openssl x509 -in packaging/certs/russian_trusted_root_ca.pem -noout -subject -dates
# 3. Проверить, что цепочка прошла:
uv run python scripts/check_tls.py
uv run chernysh doctor          # строка CA-бандл должна позеленеть
```

## Что осталось

1. **Готово**: обе точки публикации на одной истории без `api.yml`.
2. **Ключи и секреты на этой машине** не заведены: `chernysh config set-key
   --profile gigachat` (иначе `doctor` и чат работают только с локальным профилем).
3. **Ручная приёмка П‑1** на машине со скринридером — заполнить таблицу в
   `docs/acceptance-p1-f2.md` (шаги 6.1–6.7, 7, 9) и `docs/acceptance-p1-f1.md`
   (шаги 1–4, 8–10). Без живого NVDA/Orca это не проверяется.
4. **Кнопки 1/2/3 подтверждения** — перенесены в Ф3 (§7: в line-mode ввод
   `д/н/объясни` готов, кнопки — веб).
5. **Ф3 web GUI** — начать с `docs/plan-f3.md` (его ещё нет) по ТЗ §10: четыре
   панели, SSE, `F6`/`Alt+*`, `F4`, `F7`, ARIA-контракт, axe в CI; там же решить
   открытые вопросы: `User-Agent` для `web_fetch` (ADR-0016) и `execution_steps`
   из v2 для `#trace` (§19).
6. **CI** — `.github/workflows/` в репозитории нет, хотя §14 требует ворота (и на
   GitHub они бы уже заработали); минимум: `ruff check`, `ruff format --check`,
   `mypy`, `pytest -m "not network"` на Windows и Linux.
