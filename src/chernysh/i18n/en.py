"""Английский каталог — задел (ТЗ §1: «en — задел»).

Отсутствующие ключи падают на ``ru`` (см. :func:`chernysh.i18n.t`), поэтому здесь
только каркас фраз, не участвующих в golden-тестах.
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
    "speech.cancelled": "Stopped.",
    "speech.denied": "Action cancelled.",
    "cli.answer": "Assistant: ",
    "cli.prompt": "You: ",
    "cli.error_prefix": "Error: ",
    "cli.request_cancelled": "Request cancelled, partial answer kept.",
    "cli.ask_usage": "Pass the request text or pipe it into stdin.",
    "doctor.title": "Chernysh: diagnostics",
    "common.yes": "yes",
    "common.no": "no",
}
