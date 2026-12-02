"""Русский каталог (дефолтная локаль, ТЗ §1).

Тексты §4.4 и §4.5 сохранены буквально — их проверяют golden-тесты
(``tests/test_spoken_golden.py``). Числа передаются цифрами: перевод чисел в
слова — задача ``a11y/speakable.py`` (Ф1), а не ядра (ТЗ §8.2, приложение B).
"""

MESSAGES: dict[str, str] = {
    # --- §4.5: маппинг ошибок в речь (базовая часть, общая для провайдеров) ---
    "error.auth.spoken": "Ключ доступа не принят. Проверьте ключ в настройках.",
    "error.forbidden.spoken": "Нет доступа к модели. Проверьте тариф.",
    "error.quota.spoken": "Закончилась квота провайдера.",
    "error.model_unavailable.spoken": "Модель недоступна. Выберите другую, клавиша F4.",
    "error.too_big.spoken": (
        "Запрос слишком большой или неверный. Сократите текст или разбейте его на части."
    ),
    "error.rate_limit.spoken": "Превышен лимит запросов. Повторю через {n} секунд.",
    "error.server.spoken": "Сервис недоступен. Повторяю, попытка {n} из {total}.",
    "error.network.spoken": "Нет связи с сервером. Проверьте подключение.",
    "error.blocked.spoken": "Ответ заблокирован фильтром провайдера.",
    "error.internal.spoken": "Внутренняя ошибка приложения. Повторите позже.",
    "error.timeout.spoken": "Сервер не отвечает. Пробую снова.",
    # одно уточнение от адаптера (ТЗ §4.5)
    "error.hint.gigachat_404": "Попробуйте GigaChat-2.",
    "error.hint.openai_401": "Проверьте base_url и ключ.",
    # --- §4.4: правила деградации ---
    "cap.degraded.tools": "Модель не поддерживает инструменты. Работаю в режиме диалога.",
    "cap.degraded.stream": "Модель отвечает целиком, придётся подождать.",
    "cap.degraded.json_schema": (
        "Строгий формат ответа не поддерживается: буду просить JSON в тексте и проверять "
        "его перед выполнением."
    ),
    "cap.degraded.token_count": "Счёт токенов недоступен: считаю примерно, с запасом.",
    "cap.degraded.reasoning": (
        "Провайдер не отдаёт ход рассуждений — в панели «Ход работы» только мои шаги."
    ),
    # --- §8.2: golden-строки ---
    "speech.request_sending": "Отправляю запрос.",
    "speech.tool_step": "Шаг {step}. {action}",
    "speech.done": "Ответ готов. {count} предложений.",
    "speech.cancelled": "Остановлено.",
    "speech.denied": "Действие отменено.",
    "speech.approval": "Требуется подтверждение. {title}: {detail}. Да, нет или объясни.",
    "speech.panel_summary": "Панель {pane}. {summary}",
    "speech.panel_empty": "Панель {pane} пуста.",
    # --- CLI line-mode (ТЗ §11) ---
    "cli.prompt": "Вы: ",
    "cli.answer": "Ассистент: ",
    "cli.error_prefix": "Ошибка: ",
    "cli.cancelled_mark": "остановлено",
    "cli.partial_saved": "Черновик ответа сохранён в истории.",
    "cli.no_response": "Модель не вернула текста.",
    "cli.request_cancelled": "Запрос отменён, частичный ответ сохранён.",
    "cli.ask_usage": "Укажите текст запроса или передайте его в stdin.",
    # --- команды (ТЗ §5, §16 Ф0) ---
    "cmd.ask.text": "Текст запроса. Пусто — прочитать из stdin (для пайпов).",
    "cmd.ask.provider": "Имя профиля провайдера из конфига.",
    "cmd.ask.model": "Модель вместо значения из профиля.",
    "cmd.ask.no_stream": "Не стримить: вывести ответ целиком.",
    "cmd.doctor.probe": "Принудительная проба возможностей, кэш 24 часа игнорируется.",
    # --- doctor (ТЗ §5) ---
    "doctor.title": "Chernysh: диагностика",
    "doctor.version": "Версия",
    "doctor.os": "ОС",
    "doctor.python": "Python",
    "doctor.config": "Файл конфига",
    "doctor.config_missing": "не найден, использую значения по умолчанию",
    "doctor.ca": "CA-бандл",
    "doctor.ca_env": "переменная GIGACHAT_CA_BUNDLE_PATH",
    "doctor.ca_bundled": "в комплекте пакета",
    "doctor.ca_system": "системное хранилище",
    "doctor.ca_missing": "не найден, запросы к GigaChat могут падать по сертификату",
    "doctor.keyring": "Keyring",
    "doctor.keyring_ok": "доступен",
    "doctor.keyring_missing": "нет доступа, секреты только из переменных окружения",
    "doctor.profile": "Активный профиль",
    "doctor.provider": "Провайдер",
    "doctor.model": "Модель",
    "doctor.base_url": "Адрес",
    "doctor.token": "Токен",
    "doctor.token_ok": "получен, истекает через {n} секунд",
    "doctor.token_missing": "не получен: {reason}",
    "doctor.balance": "Баланс",
    "doctor.balance_value": "{n} токенов",
    "doctor.reachable": "Доступность адреса",
    "doctor.reachable_ok": "отвечает",
    "doctor.reachable_fail": "не отвечает по адресу {url}",
    "doctor.models": "Модели",
    "doctor.models_count": "доступно моделей: {n}",
    "doctor.models_none": "список моделей недоступен",
    "doctor.capabilities": "Возможности",
    "doctor.cap_line": "{name}: {value}",
    "doctor.speech_note": "канал речи — Ф0 не проверяет (Ф1)",
    "doctor.storage_note": "хранилище истории — Ф0 не проверяет (Ф1)",
    "doctor.sandbox": "Права на sandbox",
    "doctor.sandbox_ok": "доступ на запись есть",
    "doctor.sandbox_fail": "нет доступа на запись в {path}",
    "doctor.summary.gigachat": "{provider}, модель {model}, токен {token}, инструменты {tools}.",
    "doctor.summary.unreachable": "Локальный сервер не отвечает по адресу {url}.",
    "doctor.probe_failed": "Проба не выполнена: {reason}",
    # --- общие слова ---
    "common.yes": "есть",
    "common.no": "нет",
    "common.skipped": "пропущено",
    "common.fail": "сбой",
    "common.unknown": "неизвестно",
    # --- секреты (ТЗ §5) ---
    "secret.prompt": "Ключ авторизации (вводится без эха): ",
    "secret.saved": "Секрет сохранён в keyring, запись {name}.",
    "secret.not_saved": "Keyring недоступен, секрет не сохранён.",
    "secret.set_hint": "Задайте ключ: chernysh config set-key --profile {profile}",
    "config.path": "Файл конфигурации",
    "config.active": "Активный профиль",
    "config.providers": "Профили",
    "config.kind": "Тип",
    "config.model": "Модель",
    "config.masked": "скрыто",
    "config.profile_missing": "Профиль {name} не найден в конфиге.",
}
