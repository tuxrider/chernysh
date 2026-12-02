# ADR-0004. CA-бандл: эмпирическая проверка TLS и статус `doctor`

- Статус: принята
- Фаза: Ф0
- Касается: ТЗ §4.2 (порядок поиска CA), §5 (`doctor`), §15 (бандл в поставке), §18 (риск)

## Контекст

ТЗ требует: «в дистрибутив включается CA-бандл Минцифры», а `doctor` должен быть
«зелёным на Win и Linux» (DoD Ф0). Возникает конфликт: если отсутствие бандла —
ошибка, то `doctor` не может быть зелёным на машине, где корень Минцифры не
установлен, даже когда пользователь работает только с локальной моделью.

Проверено эмпирически (`scripts/check_tls.py`, Windows 11 AMD64, Python 3.12.10,
certifi из `.venv`, 2026-12-02):

```text
api.giga.chat:443        system-store -> FAIL verify: unable to get local issuer certificate
api.giga.chat:443        certifi      -> FAIL verify: unable to get local issuer certificate
api.giga.chat:9443       system-store -> FAIL net: ConnectionRefusedError [WinError 10061]
api.giga.chat:9443       certifi      -> FAIL net: ConnectionRefusedError [WinError 10061]
ngw.devices.sberbank.ru:9443 system-store -> FAIL verify: self-signed certificate in chain
ngw.devices.sberbank.ru:9443 certifi      -> FAIL verify: self-signed certificate in chain
```

## Выводы

1. **GigaChat без своего корня не верифицируется** ни системным хранилищем, ни
   certifi: цепочка обрывается на самоподписанном корне Минцифры. Значит
   `verify=<ca_bundle>` — не опция, а условие работоспособности провайдера
   `gigachat`, и бандл обязан ехать в поставке (ТЗ §15).
2. **Порт 9443 относится только к OAuth-хосту** `ngw.devices.sberbank.ru`.
   `api.giga.chat` слушает 443, на 9443 соединение отвергается. Это подтверждает
   базовый адрес из ТЗ §4.1 (`https://api.giga.chat/v1`) и исключает вариант
   «всё на 9443».
3. Ошибка — разные: `unable to get local issuer certificate` у API-хоста и
   `self-signed certificate in certificate chain` у авторизационного. Пользователю
   нельзя показывать трейсбек: обе должны попадать в ветку `network`/`auth` с
   внятной фразой (ТЗ §4.2: «при ошибке сертификата — озвученная подсказка»).

## Решение

- `doctor` оценивает CA относительно **типа активного профиля**:
  `kind = "gigachat"` и бандла нет → красная строка и ненулевой код выхода;
  `kind = "openai"` → строка информационная, `doctor` остаётся зелёным
  (локальному серверу чужие корни не нужны).
- Порядок поиска не меняется (env → бандл пакета → системное хранилище, ТЗ §4.2).
- `packaging/certs/` получает заглушку с инструкцией, откуда взять PEM; сам
  сертификат в репозиторий не коммитится (происхождение и актуальность проверяются
  на этапе поставки, Ф6).
- Ошибки `ssl`/`httpx` маппятся в `error.network.spoken`; текст сертификата в
  озвучку не попадает.

## Последствия

- DoD Ф0 («`doctor` зелёный на Win и Linux») достижим без установки корня
  Минцифры — при локальном профиле.
- Для `gigachat`-профиля в CI нужен фейковый транспорт: реальный TLS к Sberbank
  в тесты не ходит (см. `tests/helpers.py::ScriptedServer`).
- §19 ТЗ дополнен пунктом про актуальный выпуск корня и его SHA-256 (Ф6).
