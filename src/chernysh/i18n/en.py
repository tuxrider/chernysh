"""Английский каталог — задел (ТЗ §1: «en — задел»).

Отсутствующие ключи падают на ``ru`` (см. :meth:`chernysh.i18n.Translator.t`),
поэтому здесь только каркас фраз, не участвующих в golden-тестах. Данные локали
(числительные, падежи, даты) обязательны: :mod:`chernysh.a11y.speakable` зовёт
их по протоколу локали, а не ветвлением по имени языка (ТЗ §17.5).
"""

MESSAGES: dict[str, str] = {
    "error.auth.spoken": "Access key rejected. Check the key in settings.",
    "error.forbidden.spoken": "No access to the model. Check your plan.",
    "error.quota.spoken": "Provider quota is exhausted.",
    "error.model_unavailable.spoken": "Model unavailable. Pick another one, key F4.",
    "error.too_big.spoken": "Request is too large or invalid. Shorten or split the text.",
    "error.rate_limit.spoken": "Rate limit exceeded. Retrying in {n} seconds.",
    "error.server.spoken": "Service unavailable. Retrying, attempt {n} of {total}.",
    "error.network.spoken": "No connection to the server. Check your network.",
    "error.blocked.spoken": "Response blocked by the provider filter.",
    "error.internal.spoken": "Internal application error. Try again later.",
    "cap.degraded.tools": "The model has no tool support. Working in dialog mode.",
    "cap.degraded.stream": "The model answers in full, please wait.",
    "speech.request_sending": "Sending request.",
    "speech.done": "Answer ready. {count} sentences.",
    "speech.tool_step": "Step {step}. {action}",
    "speech.approval": "Confirmation needed. {title}: {detail}. Yes, no, or explain.",
    "speech.panel_summary": "Panel {pane}. {summary}",
    "speech.panel_empty": "Panel {pane} is empty.",
    "speech.cancelled": "Stopped.",
    "speech.denied": "Action cancelled.",
    # --- §3: what to say for bus events (a11y/announce.py) ---
    "speech.explain": "Let me explain. {text}",
    "status.connecting": "Connecting.",
    "pane.dialog": "Dialogue",
    "pane.trace": "Work log",
    "pane.answer": "Answer",
    "tool.read_file": "Reading file {path}.",
    "tool.write_file": "Writing file {path}.",
    "tool.edit_file": "Editing file {path}.",
    "tool.search": "Searching for {query}.",
    "tool.run_shell": "Running command {command}.",
    "tool.webfetch": "Opening page {url}.",
    "tool.other": "Running {name}.",
    "speech.code_notice": "Code snippet, {count}. Read it in full?",
    "speech.table_notice": "Table, {count}. Read it in full?",
    "speech.long_token": "long code",
    "speech.latin_word": "latin word {token}",
    "sym.colon": "colon",
    "sym.slash": "slash",
    "sym.backslash": "backslash",
    "sym.tilde": "tilde",
    "sym.arrow": "arrow",
    "unit.line": "line;lines",
    "unit.sentence": "sentence;sentences",
    "unit.step": "step;steps",
    "unit.error": "error;errors",
    "unit.second": "second;seconds",
    "abbr.td": "and so on",
    "abbr.tp": "and so forth",
    "abbr.sm": "see",
    "abbr.ris": "figure",
    "abbr.g": "city",
    "abbr.ul": "street",
    "abbr.dr": "others",
    "abbr.rub": "rubles",
    "cli.answer": "Assistant: ",
    "cli.prompt": "You: ",
    "cli.error_prefix": "Error: ",
    "cli.request_cancelled": "Request cancelled, partial answer kept.",
    "cli.ask_usage": "Pass the request text or pipe it into stdin.",
    "doctor.title": "Chernysh: diagnostics",
    "common.yes": "yes",
    "common.no": "no",
}

_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def num_words(value: int, *, capitalize: bool = False, gender: str = "m") -> str:
    """Английские числительные — цифрами: слова до 20 требуются только ``ru`` (§8.2)."""
    del capitalize, gender
    return str(value)


def unit_gender(key: str) -> str:
    """В английском род числительному не нужен."""
    del key
    return "m"


def plural_index(value: int, forms: int) -> int:
    """В английском две формы: «one line», «two lines»."""
    del forms
    return 0 if value == 1 else 1


def date_phrase(day: int, month: int, year: int) -> str:
    """Дата как есть: TTS произносит ``March 25, 2024`` корректно (§8.5).

    Example:
        >>> date_phrase(25, 3, 2024)
        'March 25, 2024'
    """
    return f"{_MONTHS[month - 1]} {day}, {year}"
