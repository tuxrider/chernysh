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
    "speech.done": "Answer ready. {count}.",
    "speech.tool_step": "Step {step}. {action}",
    "speech.approval": "Confirmation needed. {title}: {detail}. Yes, no, or explain.",
    "speech.panel_summary": "Panel {pane}. {summary}",
    "speech.panel_empty": "Panel {pane} is empty.",
    "speech.cancelled": "Stopped.",
    "speech.denied": "Action cancelled.",
    # --- §9: key map and slash commands (a11y/keys.py) ---
    "speech.hint.keys": "Keys:",
    "speech.hint.commands": "Commands:",
    "speech.hint.send": "send the request (Ctrl+Enter in the web app)",
    "speech.hint.stop": "stop generation and speech; in a confirmation, answer no",
    "speech.hint.help": "every command and key, read aloud",
    "speech.hint.repeat": "repeat the last sentence",
    "speech.hint.copy": "copy the last answer",
    "speech.hint.providers": "provider and model: list, read out, switch without a restart",
    "speech.hint.next_pane": "next panel",
    "speech.hint.prev_pane": "previous panel",
    "speech.hint.pane_dialogs": "focus the dialogue list",
    "speech.hint.pane_dialog": "focus the dialogue",
    "speech.hint.pane_trace": "focus the work log",
    "speech.hint.pane_answer": "focus the answer",
    "speech.hint.speech_source": "speech source: answer, work log, off",
    "speech.hint.verbosity": "detail: brief, normal, full",
    "speech.hint.explain": "explain the last answer",
    "speech.hint.new_dialog": "new dialogue",
    "speech.hint.save": "save or export the answer",
    "speech.hint.sessions": "list of dialogues",
    "speech.hint.palette": "command palette",
    "speech.hint.status": "status: model, tokens, balance",
    "speech.hint.quit": "quit",
    "speech.hint.show_key": "report the name of a pressed key",
    "speech.cmd.help": "Key and command reference, read aloud.",
    "speech.cmd.new": "Start a new dialogue.",
    "speech.cmd.sessions": "Show the list of dialogues.",
    "speech.cmd.open": "Open dialogue number N.",
    "speech.cmd.model": "Switch the model without a restart.",
    "speech.cmd.provider": "Switch the provider profile.",
    "speech.cmd.stop": "Stop generation and speech.",
    "speech.cmd.repeat": "Repeat the last sentence.",
    "speech.cmd.save": "Export the answer: md, txt or html.",
    "speech.cmd.speak": "Speech: on, off or a source — answer, trace.",
    "speech.cmd.verbosity": "Speech detail: brief, normal, detailed.",
    "speech.cmd.explain": "Ask for an explanation of the last answer.",
    "speech.cmd.status": "Model, tokens, balance.",
    "speech.cmd.key": "Report the name of the next pressed key.",
    "speech.cmd.quit": "Leave chernysh.",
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
    "cli.partial_saved": "The draft answer stays in history.",
    "cli.no_response": "The model returned no text.",
    "cli.interrupt": "Interrupted; the prompt comes back.",
    "chat.hello": "Profile {name}, model {model}. /help lists commands, /quit leaves.",
    "chat.bye": "Dialog saved. Start chat again to continue.",
    "chat.unknown_command": "There is no command {name}. /help lists them.",
    "chat.need_name": "{cmd} needs an argument — /help shows the format.",
    "chat.no_profile": "No profile named {name}. Chernysh config show lists them.",
    "chat.no_config": (
        "No config file yet. Run chernysh config init, then chernysh config set-key."
    ),
    "chat.no_secret": (
        "Profile {name}: no secret stored. Run chernysh config set-key — the prompt stays hidden."
    ),
    "chat.model_now": "Model: {name}.",
    "chat.provider_now": "Profile {name}, model {model}.",
    "chat.no_dialogs": "No dialogs yet.",
    "chat.untitled": "untitled",
    "chat.dialog_opened": "Dialog opened, {n} entries.",
    "chat.no_dialog": "No dialog {name}. /sessions lists them.",
    "chat.nothing_to_stop": "Nothing to stop right now.",
    "chat.nothing_to_repeat": "There is no last answer — ask first.",
    "chat.nothing_to_save": "Nothing to save — the dialog is empty.",
    "chat.saved": "Saved to: {path}.",
    "chat.speech_sr": "The screen reader is voicing; I stay quiet.",
    "chat.speech_now": "Speech is on: {mode}.",
    "chat.no_speech_backend": (
        "Speech is unavailable: no backend answered. Chernysh doctor explains."
    ),
    "chat.need_speech_mode": "Pick a speech mode: on, off, answer, trace or sr.",
    "chat.verbosity_now": "Speech detail: {mode}.",
    "chat.need_verbosity": "Pick a level: brief, normal or detailed.",
    "chat.need_key": "/key wants a key, for example /key F7.",
    "chat.unknown_key": "Key {key} is not in the map. /help shows what is.",
    "chat.status_provider": "Profile {name}, model {model}.",
    "chat.status_speech": "Speech: {mode}, detail: {verbosity}.",
    "chat.status_dialog": "Dialog {id}, {n} entries.",
    "chat.status_locale": "Interface language: {locale}.",
    # --- цикл агента (ТЗ §6.1–§6.2) ---
    "agent.system": (
        "Answer in English if the user asks for it, otherwise keep their language. No markdown "
        "markup: lists as dashes on new lines, no asterisks, headings or tables unless asked. "
        "Spell formulas in words; put LaTeX in its own labelled block. Be brief by default. "
        "Never print paths or commands without saying what they do. Never claim an action you "
        "did not perform with a tool."
    ),
    "agent.explain": "Explain in three points what your previous answer is based on. No preamble.",
    "agent.tools_unsupported": "Tools arrive in phase two, answering without them.",
    "agent.max_steps": ("Step limit {n} exceeded — stopping so the requests do not loop."),
    "cli.new_dialog": "New dialog",
    "cli.export.model": "Model",
    "cli.export.masked": "[redacted]",
    "doctor.title": "Chernysh: diagnostics",
    "common.yes": "yes",
    "common.no": "no",
    # --- остальное: CLI, diagnose, конфиг, секреты (§17.5: ключей как в ru) ---
    "cli.cancelled_mark": "stopped",
    "cmd.ask.text": "Request text. Empty — read stdin (for pipes).",
    "cmd.ask.provider": "Provider profile name from the config.",
    "cmd.ask.model": "Model instead of the profile value.",
    "cmd.ask.no_stream": "Do not stream: print the answer at once.",
    "cmd.doctor.probe": "Force a capability probe, ignore the 24 hour cache.",
    "common.fail": "failed",
    "common.skipped": "skipped",
    "common.unknown": "unknown",
    "config.active": "Active profile",
    "config.kind": "Type",
    "config.masked": "hidden",
    "config.model": "Model",
    "config.path": "Config file",
    "config.profile_missing": "Profile {name} is not in the config.",
    "config.providers": "Profiles",
    "cap.degraded.json_schema": (
        "Strict response format is not supported: I will ask for JSON in the text and check it "
        "before acting."
    ),
    "cap.degraded.reasoning": (
        "The provider does not return reasoning, so the Work panel shows only my steps."
    ),
    "cap.degraded.token_count": "Token counting is unavailable: I estimate with a margin.",
    "doctor.backend.log": "speech.log journal",
    "doctor.backend.nvda": "NVDA",
    "doctor.backend.sapi": "SAPI 5 (Windows)",
    "doctor.backend.speechd": "speechd (Orca)",
    "doctor.backend.player": "offline synthesis (phase five stub)",
    "doctor.backend.unknown": "channel {name}",
    "doctor.balance": "Balance",
    "doctor.balance_value": "{n} tokens",
    "doctor.base_url": "Address",
    "doctor.ca": "CA bundle",
    "doctor.ca_bundled": "shipped with the package",
    "doctor.ca_env": "GIGACHAT_CA_BUNDLE_PATH variable",
    "doctor.ca_missing": "not found, GigaChat requests may fail on the certificate",
    "doctor.ca_system": "system store",
    "doctor.cap_cache": "Probe cache",
    "doctor.cap_cache_age": "{h} h ago (key {cap})",
    "doctor.cap_cache_expired": "expired: {h} h ago, probe needed (key {cap})",
    "doctor.cap_cache_none": "no rows — the probe has not run yet ({cap})",
    "doctor.cap_line": "{name}: {value}",
    "doctor.capabilities": "Capabilities",
    "doctor.config": "Config file",
    "doctor.config_missing": "not found, using defaults",
    "doctor.keyring": "Keyring",
    "doctor.keyring_ok": "available",
    "doctor.keyring_missing": "no access, secrets from environment variables only",
    "doctor.model": "Model",
    "doctor.models": "Models",
    "doctor.models_count": "models available: {n}",
    "doctor.models_none": "model list unavailable",
    "doctor.os": "OS",
    "doctor.probe_failed": "Probe did not run: {reason}",
    "doctor.profile": "Active profile",
    "doctor.provider": "Provider",
    "doctor.python": "Python",
    "doctor.reachable": "Address reachable",
    "doctor.reachable_ok": "yes",
    "doctor.reachable_fail": "no answer at {url}",
    "doctor.sandbox": "Sandbox permissions",
    "doctor.sandbox_ok": "write access granted",
    "doctor.sandbox_fail": "no write access to {path}",
    "doctor.speech": "Speech",
    "doctor.speech_channel": "Chernysh is speaking: {label}",
    "doctor.speech_off": 'off (speech.source = "off")',
    "doctor.sr_found": "screen reader: {label} reads the terminal (§11)",
    "doctor.sr_none": "no screen reader found: with sr Chernysh stays quiet (§11)",
    "doctor.speech_unavailable": "no speech channel available: {reason}",
    "doctor.storage": "History",
    "doctor.storage_empty": "file not created yet",
    "doctor.storage_fail": "file cannot be read: {reason}",
    "doctor.storage_ok": "schema {v}, {n} messages",
    "doctor.summary.gigachat": "{provider}, model {model}, token {token}, tools {tools}.",
    "doctor.summary.unreachable": "The local server does not answer at {url}.",
    "doctor.token": "Token",
    "doctor.token_ok": "obtained, expires in {n} seconds",
    "doctor.token_missing": "not obtained: {reason}",
    "doctor.version": "Version",
    "error.hint.gigachat_404": "Try GigaChat-2.",
    "error.hint.openai_401": "Check base_url and the key.",
    "error.timeout.spoken": "The server is not answering. Retrying.",
    "secret.not_saved": "Keyring unavailable, secret not saved.",
    "secret.prompt": "Access key (typed without echo): ",
    "secret.saved": "Secret saved in the keyring, entry {name}.",
    "secret.set_hint": "Set the key: chernysh config set-key --profile {profile}",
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
    """Дата как есть: TTS произносит ``March 25, 2024`` корректно (§8, п. 5).

    Example:
        >>> date_phrase(25, 3, 2024)
        'March 25, 2024'
    """
    return f"{_MONTHS[month - 1]} {day}, {year}"
