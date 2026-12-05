"""Русский каталог (дефолтная локаль, ТЗ §1).

Тексты §4.4 и §4.5 сохранены буквально — их проверяют golden-тесты
(``tests/test_spoken_golden.py``). Числа в шаблонах передаются цифрами: слова до 20
произносит вызывающая сторона через :func:`num_words` (ТЗ §8.2), а не ядро и не
``a11y/speakable.py`` — иначе golden-строки §8.2 («Шаг 2. …», «через 12 секунд»)
разошлись бы с речью.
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
    "error.cert.spoken": (
        "Сертификат сервера не пройден: нужен корневой сертификат Минцифры. "
        "Укажите путь к бандлу: GIGACHAT_CA_BUNDLE_PATH или ca_bundle в профиле."
    ),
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
    "speech.done": "Ответ готов. {count}.",
    "speech.cancelled": "Остановлено.",
    "speech.denied": "Действие отменено.",
    "speech.approval": "Требуется подтверждение. {title}: {detail}. Да, нет или объясни.",
    "speech.panel_summary": "Панель {pane}. {summary}",
    "speech.panel_empty": "Панель {pane} пуста.",
    # --- §3: что говорить на события шины (a11y/announce.py) ---
    "speech.explain": "Поясняю. {text}",
    "status.connecting": "Подключаюсь.",
    "pane.sessions": "Диалоги",
    "pane.dialog": "Диалог",
    "pane.trace": "Ход работы",
    "pane.answer": "Ответ",
    "tool.list_dir": "Смотрю содержимое папки {path}.",
    "tool.read_file": "Читаю файл {path}.",
    "tool.write_file": "Записываю файл {path}.",
    "tool.edit_file": "Правлю файл {path}.",
    "tool.search": "Ищу {query}.",
    "tool.run_shell": "Выполняю команду {command}.",
    "tool.web_fetch": "Открываю страницу {url}.",
    "tool.other": "Выполняю {name}.",
    # --- инструменты: сводки, ошибки, описания для модели (§7, §17.5) ---
    "tool.fs.read_file.desc": (
        "Прочитать текстовый файл внутри песочницы; можно указать "
        "первую строку и сколько строк взять."
    ),
    "tool.fs.list_dir.desc": "Список файлов и папок внутри песочницы с ограничением глубины.",
    "tool.fs.write_file.desc": "Создать или целиком перезаписать текстовый файл внутри песочницы.",
    "tool.fs.edit_file.desc": (
        "Заменить в файле точный фрагмент old на new; нужно одно однозначное совпадение."
    ),
    "tool.search.desc": (
        "Найти подстроку в файлах песочницы; вернуть файл, номер строки и строку."
    ),
    "tool.shell.desc": (
        "Выполнить команду без оболочки; вернуть вывод и код возврата. "
        "Всегда требует подтверждения."
    ),
    "tool.fs.arg.path": "Путь к файлу или папке внутри песочницы",
    "tool.fs.arg.content": "Полный текст файла",
    "tool.fs.arg.old": "Фрагмент, который нужно найти",
    "tool.fs.arg.new": "Фрагмент, который поставить вместо него",
    "tool.fs.arg.start_line": "Номер первой строки, начиная с 1",
    "tool.fs.arg.max_lines": "Сколько строк прочитать",
    "tool.fs.arg.depth": "Насколько глубоко спускаться в подпапки; 0 — только сама папка",
    "tool.search.arg.query": "Что искать в файлах",
    "tool.search.arg.glob": "Ограничить файлы шаблоном, например *.py",
    "tool.search.arg.max_results": "Максимум совпадений в ответе",
    "tool.search.arg.context": "Сколько соседних строк показать вокруг совпадения",
    "tool.shell.arg.command": "Команда и её аргументы одной строкой",
    "tool.shell.arg.timeout": "Сколько секунд ждать команду; 0 — взять из конфига",
    "tool.title.file": "Изменить файл {path}",
    "tool.title.shell": "Выполнить {command}",
    "tool.shell.detail": "Без оболочки, {n} слов в команде, жду до {timeout} с",
    "tool.shell.ok": "Команда завершилась без ошибок",
    "tool.shell.code": "Код возврата {code}",
    "tool.shell.cut": "вывод обрезан, {n} строк",
    "tool.shell.empty": "Команда не указана",
    "tool.shell.timeout": "Команда прервана по таймауту {seconds} с: {command}",
    "tool.shell.interactive": "Интерактивная команда запрещена: {name}",
    "tool.shell.wrapper": "Оболочки и обёртки запрещены: {name}",
    "tool.web.desc": (
        "Открыть страницу по ссылке http или https и вернуть её текст. "
        "Первая страница на новом домене требует подтверждения."
    ),
    "tool.web.arg.url": "Полный адрес страницы, только http или https",
    "tool.title.web": "Открыть {host}",
    "tool.web.detail": "только текст, до {size} КБ",
    "tool.web.summary": "Прочитано {size} байт с {host}",
    "tool.web.cut": "Прочитано {size} байт с {host}, страница обрезана",
    "tool.web.cut_note": "Страница обрезана по лимиту {size} байт",
    "tool.web.blank": "{host}: в странице нет текста",
    "tool.web.empty": "Адрес страницы не указан",
    "tool.web.scheme": "Открывать можно только ссылки http и https",
    "tool.web.host": "Не похоже на адрес сайта: {host}",
    "tool.web.port": "Неверный порт в адресе: {host}",
    "tool.web.credentials": "Логин и пароль в адресе запрещены: {host}",
    "tool.web.local": "Локальные адреса закрыты: {host}",
    "tool.web.private": "Закрытые сети недоступны: {host}",
    "tool.web.resolve": "Не могу найти адрес сайта: {host}",
    "tool.web.redirects": "Слишком много перенаправлений: {host}",
    "tool.web.status": "Страница не открылась, код {code}",
    "tool.web.timeout": "Страница не ответила за {seconds} с",
    "tool.web.network": "Страница не открылась: {host}",
    "tool.web.nontext": "Это не текст: {type}",
    "tool.web.unknown_type": "Это не текст",
    "tool.read.summary": "Строки {a}-{b} из {total} в {path}",
    "tool.write.summary": "Записано {size} байт в {path}",
    "tool.edit.summary": "Изменено в {path}: совпадений {hits}",
    "tool.list.summary": "Показано {n}",
    "tool.list.summary_cut": "Показаны первые {n} записей, остальное обрезано",
    "tool.search.summary": "Найдено {n}",
    "tool.search.summary_cut": "Показаны первые {n} совпадений, остальное обрезано",
    "tool.search.empty": "Совпадений не найдено",
    "tool.diff.added": "добавлено {count}",
    "tool.diff.removed": "удалено {count}",
    "tool.diff.same": "без изменений",
    "tool.diff.both": "добавлено {add}, удалено {removed}",
    "tool.approve.explain": "{title}: подробности построчно",
    "tool.approve.timeout": "Подтверждение не получено, действие отменено",
    "tool.denied.summary": "Отклонено: {name}",
    "tool.denied.model": (
        "Пользователь отказал в действии «{name}». Не выполняй его и не предлагай "
        "то же без новой просьбы."
    ),
    "tool.err.unknown": "Неизвестный инструмент {name}",
    "tool.err.empty": "Инструмент вернул пустой вывод",
    "tool.err.internal": "Инструмент завершился ошибкой",
    "tool.err.outside": "Файл вне песочницы: {path}",
    "tool.err.not_found": "Файл не найден: {path}",
    "tool.err.not_dir": "Это не папка: {path}",
    "tool.err.binary": "Файл не текстовый: {path}",
    "tool.err.past_end": "В {path} всего {total}, запрошена строка {line}",
    "tool.err.no_match": "В {path} нет такого фрагмента",
    "tool.err.ambiguous": "В {path} несколько совпадений — уточни фрагмент",
    "tool.err.empty_old": "Пустой фрагмент для замены",
    "tool.err.too_large": "Файл слишком большой: {size} байт, максимум {limit}",
    "tool.err.timeout": "Действие превысило {seconds} с",
    # --- §8, п. 4–6: нормализация текста для речи (a11y/speakable.py) ---
    "speech.code_notice": "Фрагмент кода, {count}. Сказать полностью?",
    "speech.table_notice": "Таблица, {count}. Сказать полностью?",
    "speech.long_token": "длинный код",
    "speech.latin_word": "латинское слово {token}",
    "sym.colon": "двоеточие",
    "sym.slash": "слэш",
    "sym.backslash": "обратный слэш",
    "sym.tilde": "тильда",
    "sym.arrow": "стрелка",
    "unit.line": "строка;строки;строк",
    "unit.sentence": "предложение;предложения;предложений",
    "unit.step": "шаг;шага;шагов",
    "unit.error": "ошибка;ошибки;ошибок",
    "unit.second": "секунда;секунды;секунд",
    "unit.entry": "запись;записи;записей",
    "unit.hit": "совпадение;совпадения;совпадений",
    "abbr.td": "так далее",
    "abbr.tp": "тому подобное",
    "abbr.sm": "смотри",
    "abbr.ris": "рисунок",
    "abbr.g": "город",
    "abbr.ul": "улица",
    "abbr.dr": "другие",
    "abbr.rub": "рублей",
    # --- CLI line-mode (ТЗ §11) ---
    "cli.prompt": "Вы: ",
    "cli.answer": "Ассистент: ",
    "cli.error_prefix": "Ошибка: ",
    "cli.cancelled_mark": "остановлено",
    "cli.partial_saved": "Черновик ответа сохранён в истории.",
    "cli.no_response": "Модель не вернула текста.",
    "cli.request_cancelled": "Запрос отменён, частичный ответ сохранён.",
    "cli.ask_usage": "Укажите текст запроса или передайте его в stdin.",
    "cli.interrupt": "Прервано; печатаю приглашение снова.",
    "chat.hello": "Профиль {name}, модель {model}. /help — команды, /quit — выход.",
    "chat.bye": "Диалог сохранён. Запустите chat снова, чтобы продолжить.",
    "chat.unknown_command": "Команды {name} нет. /help покажет список.",
    "chat.need_name": "После {cmd} нужен параметр — формат покажет /help.",
    "chat.no_profile": "Профиля {name} нет в конфиге. Chernysh config show покажет, какие есть.",
    "chat.no_config": (
        "Файла конфигурации нет. Создайте его: chernysh config init, затем chernysh config set-key."
    ),
    "chat.no_secret": (
        "Профиль {name}: секрет не сохранён. Введите chernysh config set-key "
        "— запрос скрыт от экрана."
    ),
    "chat.model_now": "Модель: {name}.",
    "chat.provider_now": "Профиль {name}, модель {model}.",
    "chat.choose_provider": "Выберите номер профиля:",
    "chat.no_dialogs": "Пока ни одного диалога.",
    "chat.untitled": "без названия",
    "chat.dialog_opened": "Диалог открыт, реплик: {n}.",
    "chat.no_dialog": "Диалога {name} нет. /sessions покажет список.",
    "chat.nothing_to_stop": "Сейчас нечего останавливать.",
    "chat.nothing_to_repeat": "Последнего ответа нет — сначала спросите.",
    "chat.nothing_to_save": "Сохранять нечего — диалог пуст.",
    "chat.saved": "Сохранено в файл: {path}.",
    "chat.speech_sr": "Озвучку ведёт скринридер, я молчу.",
    "chat.speech_now": "Озвучка включена: {mode}.",
    "chat.no_speech_backend": (
        "Речь недоступна: бэкенд не поднялся. Chernysh doctor объяснит причину."
    ),
    "chat.need_speech_mode": "Нужен режим озвучки: on, off, answer, trace или sr.",
    "chat.verbosity_now": "Подробности речи: {mode}.",
    "chat.need_verbosity": "Нужен уровень: brief, normal или detailed.",
    "chat.need_key": "После /key нужна клавиша, например /key F7.",
    "chat.unknown_key": "Клавиши {key} в карте нет. /help покажет, что есть.",
    "chat.status_provider": "Профиль {name}, модель {model}.",
    "chat.status_speech": "Речь: {mode}, подробности: {verbosity}.",
    "chat.status_dialog": "Диалог {id}, реплик: {n}.",
    "chat.status_locale": "Язык интерфейса: {locale}.",
    "chat.status_tools": "Инструменты: {state}.",
    "chat.tools_on": "Инструменты включены: {names}.",
    "chat.tools_off": "Инструменты выключены: модель их не видит и не зовёт.",
    "chat.tools_none": "Разрешённых инструментов нет; /tools покажет, что есть.",
    "chat.need_tool": "Нужно имя инструмента, например /allow read_file.",
    "chat.tool_unknown": "Инструмента {name} нет. /tools покажет список.",
    "chat.tool_allowed": "{name}: разрешён до конца диалога, спрашивать не буду.",
    "chat.tool_denied": "{name}: разрешение отозвано, спрашиваю каждый раз.",
    "chat.tools_disabled": "Инструменты сейчас выключены — включите /tools on.",
    "chat.tool_state_allowed": "разрешён без вопроса",
    "chat.tool_state_ask": "спрашиваю каждый раз",
    "chat.tool_shell_locked": "run_shell подтверждается всегда — /allow его не выключает.",
    "chat.tools_needs": "требуется подтверждение",
    "chat.tools_short_off": "выключены",
    "chat.tools_short_on": "включены, без вопроса: {names}",
    "chat.tools_short_ask": "включены, каждый раз спрашиваю",
    "chat.tools_auto": "без подтверждения",
    # --- цикл агента (ТЗ §6.1–§6.2) ---
    "agent.system": (
        "Отвечай по-русски, если пользователь не просит иначе. Пиши без markdown-разметки: "
        "списки — тире с новой строки, без звёздочек, решёток и таблиц; форматируй только по "
        "явной просьбе. Формулы передавай словами, LaTeX — отдельным блоком с пометкой. "
        "Держись кратко, развёрнуто — по запросу. Не выводи пути и команды без пояснения, что "
        "они делают. Не притворяйся, что выполнил действие, если для этого не было инструмента."
    ),
    "agent.explain": "Объясни в трёх пунктах, на чём основан предыдущий ответ. Без вступлений.",
    "agent.tools_unsupported": "Инструменты включатся во второй фазе, отвечаю без них.",
    "agent.max_steps": (
        "Превышен лимит шагов ({n}) — останавливаюсь, чтобы не гонять запросы впустую."
    ),
    "cli.new_dialog": "Новый диалог",
    "cli.no_sandbox": "Песочницы {path} нет — укажите каталог или уберите --sandbox.",
    "web.url": "Откройте в браузере {url} — окно Chernysh, клавиши те же (ТЗ §10).",
    "web.missing": "Нет зависимостей окна. Установите chernysh[web]: uv sync --extra web.",
    "cli.need_approve": "--approve бывает always, writes или never; пришло {value}.",
    "cli.export.model": "Модель",
    "cli.export.masked": "«скрыто»",
    # --- команды (ТЗ §5, §16 Ф0) ---
    "cmd.ask.text": "Текст запроса. Пусто — прочитать из stdin (для пайпов).",
    "cmd.ask.provider": "Имя профиля провайдера из конфига.",
    "cmd.ask.model": "Модель вместо значения из профиля.",
    "cmd.ask.no_stream": "Не стримить: вывести ответ целиком.",
    "cmd.doctor.probe": "Принудительная проба возможностей, кэш 24 часа игнорируется.",
    # --- карта клавиш и slash-команд (ТЗ §9, a11y/keys.py) ---
    "speech.hint.keys": "Клавиши:",
    "speech.hint.commands": "Команды:",
    "speech.hint.send": "отправить запрос (в web — Control плюс Enter)",
    "speech.hint.stop": "остановить генерацию и речь; в подтверждении — нет",
    "approval.prompt": "Да, нет или объясни: ",
    "approval.esc": "Отменено клавишей Esc.",
    "speech.hint.help": "все команды и клавиши, озвучивается",
    "speech.hint.repeat": "повторить последнее предложение",
    "speech.hint.copy": "скопировать последний ответ",
    "speech.hint.providers": "провайдер и модель: список, озвучка, смена без перезапуска",
    "speech.hint.next_pane": "следующая панель",
    "speech.hint.prev_pane": "предыдущая панель",
    "speech.hint.pane_dialogs": "фокус на списке диалогов",
    "speech.hint.pane_dialog": "фокус на диалоге",
    "speech.hint.pane_trace": "фокус на ходе работы",
    "speech.hint.pane_answer": "фокус на ответе",
    "speech.hint.speech_source": "источник озвучки: ответ, ход работы, выкл",
    "speech.hint.verbosity": "подробность: кратко, обычно, подробно",
    "speech.hint.explain": "объяснить последний ответ",
    "speech.hint.new_dialog": "новый диалог",
    "speech.hint.save": "сохранить или экспортировать ответ",
    "speech.hint.sessions": "список диалогов",
    "speech.hint.palette": "палитра команд",
    "speech.hint.status": "статус: модель, токены, баланс",
    "speech.hint.quit": "выйти",
    "speech.hint.show_key": "показать имя нажатой клавиши",
    "speech.hint.tools": "какие инструменты включены",
    "speech.hint.allow": "разрешить инструмент на весь диалог",
    "speech.hint.deny": "отозвать разрешение инструмента",
    "speech.cmd.help": "Справка по клавишам и командам, озвучивается.",
    "speech.cmd.new": "Начать новый диалог.",
    "speech.cmd.sessions": "Показать список диалогов.",
    "speech.cmd.open": "Открыть диалог под номером N.",
    "speech.cmd.model": "Сменить модель без перезапуска.",
    "speech.cmd.provider": "Сменить профиль провайдера.",
    "speech.cmd.stop": "Остановить генерацию и речь.",
    "speech.cmd.repeat": "Повторить последнее предложение.",
    "speech.cmd.save": "Экспортировать ответ: md, txt или html.",
    "speech.cmd.speak": "Речь: on, off или источник — answer, trace.",
    "speech.cmd.verbosity": "Подробность речи: brief, normal, detailed.",
    "speech.cmd.explain": "Попросить объяснить последний ответ.",
    "speech.cmd.status": "Модель, токены, баланс.",
    "speech.cmd.key": "Показать имя следующей нажатой клавиши.",
    "speech.cmd.tools": "Список инструментов и их разрешения.",
    "speech.cmd.allow": "Разрешить инструмент name до конца диалога.",
    "speech.cmd.deny": "Отозвать разрешение инструмента name.",
    "speech.cmd.quit": "Выйти из chernysh.",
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
    "doctor.balance_unavailable": "не отдаётся на этом тарифе; доступ к модели это не отменяет",
    "doctor.reachable": "Доступность адреса",
    "doctor.reachable_ok": "отвечает",
    "doctor.reachable_fail": "не отвечает по адресу {url}",
    "doctor.models": "Модели",
    "doctor.models_count": "доступно моделей: {n}",
    "doctor.models_none": "список моделей недоступен",
    "doctor.capabilities": "Возможности",
    "doctor.cap_cache": "Кэш пробы",
    "doctor.cap_cache_none": "записей нет — проба ещё не выполнялась ({cap})",
    "doctor.cap_cache_age": "{h} ч назад (ключ {cap})",
    "doctor.cap_cache_expired": "просрочен: {h} ч назад, нужна проба (ключ {cap})",
    "doctor.cap_line": "{name}: {value}",
    "doctor.speech": "Речь",
    "doctor.sr_found": "читает экран: {label} (§11)",
    "doctor.sr_none": "диктор не найден: при sr Chernysh молчит, ждёт озвучки терминала (§11)",
    "doctor.sr_nvda_no_client": (
        "читает экран: NVDA (§11); речь через NVDA недоступна — "
        "nvdaControllerClient64.dll не найдена"
    ),
    "doctor.speech_off": 'выключена (speech.source = "off")',
    "doctor.speech_channel": "говорит Chernysh: {label}",
    "doctor.speech_unavailable": "нет доступного канала речи: {reason}",
    "doctor.backend.nvda": "NVDA",
    "doctor.backend.sapi": "SAPI 5 (Windows)",
    "doctor.backend.speechd": "speechd (Orca)",
    "doctor.backend.player": "офлайн-синтез (задел Ф5)",
    "doctor.backend.log": "журнал speech.log",
    "doctor.backend.unknown": "канал {name}",
    "doctor.storage": "История",
    "doctor.storage_empty": "файл ещё не создан",
    "doctor.storage_ok": "схема {v}, сообщений {n}",
    "doctor.storage_fail": "файл не читается: {reason}",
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

# --- данные локали: числительные, падежи, даты (ТЗ §8.2, §8, п. 5) ---

_UNITS = (
    "ноль",
    "один",
    "два",
    "три",
    "четыре",
    "пять",
    "шесть",
    "семь",
    "восемь",
    "девять",
    "десять",
    "одиннадцать",
    "двенадцать",
    "тринадцать",
    "четырнадцать",
    "пятнадцать",
    "шестнадцать",
    "семнадцать",
    "восемнадцать",
    "девятнадцать",
)
_TENS = {
    2: "двадцать",
    3: "тридцать",
    4: "сорок",
    5: "пятьдесят",
    6: "шестьдесят",
    7: "семьдесят",
    8: "восемьдесят",
    9: "девяносто",
}
#: порядок слов в составном числительном (§8, п. 5: «две тысячи двадцать четвёртого»)
_HUNDREDS = {
    1: "сто",
    2: "двести",
    3: "триста",
    4: "четыреста",
    5: "пятьсот",
    6: "шестьсот",
    7: "семьсот",
    8: "восемьсот",
    9: "девятьсот",
}
_THOUSANDS = {1: "тысяча", 2: "две тысячи", 3: "три тысячи", 4: "четыре тысячи"}
#: родительный падеж порядковых: даты читаются «какого числа»
_UNIT_ORD = {
    1: "первого",
    2: "второго",
    3: "третьего",
    4: "четвёртого",
    5: "пятого",
    6: "шестого",
    7: "седьмого",
    8: "восьмого",
    9: "девятого",
}
_TEEN_ORD = {
    0: "нуля",
    1: "одиннадцатого",
    2: "двенадцатого",
    3: "тринадцатого",
    4: "четырнадцатого",
    5: "пятнадцатого",
    6: "шестнадцатого",
    7: "семнадцатого",
    8: "восемнадцатого",
    9: "девятнадцатого",
}
_TENS_ORD = {
    2: "двадцатого",
    3: "тридцатого",
    4: "сорокового",
    5: "пятидесятого",
    6: "шестидесятого",
    7: "семидесятого",
    8: "восьмидесятого",
    9: "девяностого",
}
_HUNDREDS_ORD = {
    1: "сотого",
    2: "двухсотого",
    3: "трёхсотого",
    4: "четырёхсотого",
    5: "пятисотого",
    6: "шестисотого",
    7: "семисотого",
    8: "восьмисотого",
    9: "девятисотого",
}
#: месяцы в родительном падеже — «пятого мая»
MONTHS = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)


def num_words(value: int, *, capitalize: bool = False, gender: str = "m") -> str:
    """Число словами до 20, дальше цифрами (ТЗ §8.2, приложение B).

    Args:
        value: число; 21 и выше остаётся цифрами — произносит это TTS.
        capitalize: большая буква — для чисел в начале предложения
            («Ответ готов. Пять предложений.»).
        gender: род единицы измерения — «две строки», «два шага»,
            «одно предложение» (§8, п. 6); ``m`` / ``f`` / ``n``.
    """
    words = _spelled(value, gender=gender)
    if capitalize and words:
        words = words[0].upper() + words[1:]
    return words


#: род единиц измерения — числительное согласуется с последним разрядом (§8, п. 6)
UNIT_GENDER = {
    "unit.line": "f",
    "unit.error": "f",
    "unit.second": "f",
    "unit.sentence": "n",
    "unit.entry": "f",
    "unit.hit": "n",
}


def unit_gender(key: str) -> str:
    """Род единицы: ``f`` — «одна строка», ``n`` — «одно предложение»."""
    return UNIT_GENDER.get(key, "m")


def plural_index(value: int, forms: int) -> int:
    """Индекс формы числительного: «одна строка», «две строки», «пять строк».

    Args:
        value: число.
        forms: сколько форм в каталоге — для ``ru`` их три.
    """
    if forms != 3:
        return 0 if value == 1 and forms == 2 else min(1, forms - 1)
    mod10, mod100 = value % 10, value % 100
    if mod10 == 1 and mod100 != 11:
        return 0
    if 2 <= mod10 <= 4 and not 12 <= mod100 <= 14:
        return 1
    return 2


def date_phrase(day: int, month: int, year: int) -> str:
    """Дата прописью (ТЗ §8, п. 5).

    Example:
        >>> date_phrase(25, 3, 2024)
        'двадцать пятого марта две тысячи двадцать четвёртого'

    Год ровно ``2000`` даёт «две тысячи» без порядкового — форма «двухтысячного
    года» в ТЗ не задана (§19).

    Args:
        day: день, 1—31.
        month: месяц, 1—12.
        year: год.
    """
    return f"{_ordinal_genitive(day)} {MONTHS[month - 1]} {_year_phrase(year)}"


def _year_phrase(year: int) -> str:
    thousands, rest = divmod(year, 1000)
    hundreds, tail = divmod(rest, 100)
    parts: list[str] = []
    if thousands:
        parts.append(_THOUSANDS.get(thousands, str(thousands)))
    if hundreds:
        # в составном числительном склоняется последнее слово: «тысяча девятьсот
        # восемьдесят пятого»; если хвоста нет — склоняем сотни
        parts.append(_HUNDREDS[hundreds] if tail else _HUNDREDS_ORD[hundreds])
    if tail:
        parts.append(_ordinal_genitive(tail))
    return " ".join(parts)


def _ordinal_genitive(value: int) -> str:
    if value < 10:
        return _UNIT_ORD[value]
    if value < 20:
        return _TEEN_ORD[value - 10]
    tens, unit = divmod(value, 10)
    if unit:
        return f"{_TENS[tens]} {_UNIT_ORD[unit]}"
    return _TENS_ORD[tens]


_ONE = {"m": "один", "f": "одна", "n": "одно"}
_TWO = {"m": "два", "f": "две", "n": "два"}


def _spelled(value: int, *, gender: str = "m") -> str:
    if 0 <= value <= 19:
        if value in (1, 2):
            return (_ONE if value == 1 else _TWO)[gender]
        return _UNITS[value]
    if value == 20:
        return _TENS[2]
    # Дальше — цифры: §8.2 требует слов только до 20, а TTS-бэкенд не должен
    # угадывать числительные (падежная форма единицы при этом остаётся).
    return str(value)
