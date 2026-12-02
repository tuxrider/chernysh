# CA-бандл для GigaChat

Каталог для `russian_trusted_root_ca.pem`. В репозиторий сертификат **не**
коммитится: его происхождение и актуальность проверяются на этапе поставки (Ф6,
ТЗ §15).

## Как попадает в дистрибутив

1. Файл кладётся сюда под именем `russian_trusted_root_ca.pem`.
2. `pyproject.toml` (uv_build) включает каталог `packaging/` в колесо — см.
   `[tool.uv.build-backend] module-root`, при необходимости добавить
   `[tool.uv.build-backend.data-is-dir]`.
3. Клиент ищет его в порядке ТЗ §4.2:
   `GIGACHAT_CA_BUNDLE_PATH` → `packaging/certs/russian_trusted_root_ca.pem`
   рядом с пакетом → системное хранилище.
4. `chernysh doctor` проверяет наличие и краснеет только для профиля
   `kind = "gigachat"` (ADR-0004).

## Почему он вообще нужен

Замер 2026-12-02 (`scripts/check_tls.py`): цепочка и у `api.giga.chat`, и у
`ngw.devices.sberbank.ru` обрывается на самоподписанном корне, которого нет ни в
certifi, ни в системном хранилище Windows. Без бандла GigaChat не работает
вообще — это не «рекомендация», а условие (ADR-0004).

## Проверка подлинности

Перед включением в сборку зафиксировать в `docs/adr/0004-*.md` (или в §19 ТЗ):
источник скачивания, дату получения и SHA-256 файла. Проверка:

```sh
sha256sum packaging/certs/russian_trusted_root_ca.pem
openssl x509 -in packaging/certs/russian_trusted_root_ca.pem -noout -text
```
