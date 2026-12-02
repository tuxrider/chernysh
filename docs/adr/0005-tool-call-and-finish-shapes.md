# ADR-0005. Вызовы инструментов и завершения: чем GigaChat отличается от OpenAI

- Статус: принята
- Фаза: Ф0
- Касается: ТЗ §3, §4.1, §4.3, §7, §19.2, §19.6, §19.10

## Контекст

ТЗ требует, чтобы ядро не знало о протоколе (§17.12) и чтобы один сценарий на двух
провайдерах давал одинаковую последовательность `Event` (§14). Для этого адаптеры
обязаны приводить разные формы ответов к одному виду. Что именно различается —
видно только при разборе `api.yml`:

| Что | GigaChat | OpenAI-совместимые | Строки `api.yml` |
|---|---|---|---|
| Аргументы вызова | **объект** `{"city":"Болхов"}` | **строка** JSON, приходит фрагментами | 2685 `FunctionCallArgsRequest` |
| Идентификатор вызова | `functions_state_id` (v1), `tool_state_id` (v2) | `tool_calls[].id` | 2420, 3031+ |
| Место вызова в сообщении | `content[].function_call` (v2), `function_call` (v1) | `delta.tool_calls[]` | 3105, 2359 |
| Результат инструмента | v1: роль `function` + `name`; v2: `content[].function_result{name,result}` | роль `tool` + `tool_call_id` | 2244, 3031 |
| Описание инструментов | v1: `functions[]`; v2: `tools[].functions.specifications[]` | `tools[].function` | 954, 2735 |
| Терминатор потока | v1: `data: [DONE]`; v2: события `response.message.*`, **без** `[DONE]` | `data: [DONE]` | 2035, 1454 |
| `usage` в v2 | и `input_tokens/output_tokens`, и `prompt_tokens/completion_tokens` | `prompt_tokens/...` | 2961, пример 1454 |
| Причины завершения | `function_call`, `function_call_error`, `blacklist`, `request_filter`, `response_blacklist`… | `tool_calls`, `content_filter` | 2035, 2961 |
| Строгий формат ответа | `response_format = {type, schema, strict}` | `{type, json_schema:{name,schema,strict}}` | 2184, 2217 |

## Решение

1. **Каноническая последовательность событий**: дельты → `usage` → `tool_call` →
   `finish`. Оба адаптера выстраивают её сами (в GigaChat `usage` поднимается
   из того же события, что и `finish_reason`; в OpenAI чанк с `usage` приходит
   позже `finish_reason`, поэтому завершение откладывается до `[DONE]` или конца
   потока). Проверяет это `tests/test_contract.py`.
2. **`finish_reason` нормализуется таблицей** `FINISH_MAP` (§4.3 + значения из
   `api.yml`): `function_call → tool_calls`, `*-blacklist/*-filter → content_filter`,
   `function_call_error → error`. Неизвестное значение не роняет стрим: считается
   `stop`, оригинал сохраняется в `Finish.raw` для логов и ADR (ТЗ §17.11).
3. **Частичные вызовы наружу не отдаются**: `tool_call` испускается только при
   завершении `tool_calls`. Если сервер прислал фрагменты аргументов, но не сказал
   `finish_reason: tool_calls`, вызов **не** выполняется и не показывается —
   он попадает в счётчик `dropped` (§7: «никогда не выполнять догадки», §19.10).
4. **`arguments` приводятся к dict в обоих направлениях**: GigaChat получает
   объект, OpenAI — строку JSON (`json.dumps(..., ensure_ascii=False)`), склейка
   фрагментов — конкатенацией по `index`.
5. **`usage` читается с обоих наборов ключей**; если его нет — оценка `len//4` с
   `estimated=True`, которая не идёт в озвучку (§4.3).
6. **`response_format` собирается в форме своего протокола** (см. таблицу),
   включая цепочку деградаций `json_schema → json_object → без формата` (§4.3).
7. **Результат инструмента** маппится на роль и схему протокола: v1 — `function`,
   v2 — `content[].function_result`, OpenAI — `tool` + `tool_call_id`.

## Последствия

- Ядро не содержит ветвлений по протоколу: вся таблица живёт в адаптерах, общий
  вид — `Message`/`ToolCall`/`Finish` в `provider.py` (§17.12 выполнимо).
- §19.2 (`flags: ["execution_steps"]`) и точная форма `response.tool.*` остаются
  открытыми: события встроенных функций разбираются «терпимо» (несколько
  вероятных ключей), и неподтверждённое падает в `dropped`, а не в выдумку.
- §19.6 подтверждён кодом: v2 принимает `content` и массивом, и строкой —
  `gigachat_v2_content_array.txt` это фиксирует.
- Тесты-фикстуры (`tests/fixtures/sse/*.txt`) записаны по формам из `api.yml` и
  служат основой для живых записей в Ф1.
