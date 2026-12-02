"""Минимальный OpenAI-совместимый мок-сервер для проверки DoD Ф0.

Только stdlib: ``python scripts/mock_openai_server.py [порт]`` поднимает
``POST /v1/chat/completions`` с SSE-стримом (``delta.content``, фрагменты
``tool_calls`` не эмулируются) и ``GET /v1/models``. Нужен, чтобы проверить
``chernysh ask --provider local`` поверх реального сокета, а не MockTransport.

Не входит в поставку приложения; только ручная проверка и отладка.
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CHUNKS = [
    {"choices": [{"index": 0, "delta": {"role": "assistant", "content": None}}]},
    {"choices": [{"index": 0, "delta": {"content": "Привет. "}}]},
    {"choices": [{"index": 0, "delta": {"content": "Мок-сервер отвечает."}}]},
    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    {"choices": [], "usage": {"prompt_tokens": 4, "completion_tokens": 9, "total_tokens": 13}},
]


class Handler(BaseHTTPRequestHandler):
    """Два эндпоинта: чат-completions (SSE) и список моделей."""

    def do_POST(self) -> None:  # имя метода задаёт http.server
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if not self.path.endswith("/chat/completions"):
            self._json(404, {"error": {"message": "no such path"}})
            return
        if body.get("stream"):
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for chunk in CHUNKS:
                self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        self._json(
            200,
            {
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Привет. Мок-сервер отвечает."},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 4, "completion_tokens": 9, "total_tokens": 13},
            },
        )

    def do_GET(self) -> None:  # имя метода задаёт http.server
        if self.path.endswith("/models"):
            self._json(200, {"data": [{"id": "mock-model"}]})
            return
        self._json(404, {"error": {"message": "no such path"}})

    def _json(self, status: int, payload: object) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: object) -> None:
        """Лога нет: он мешает читать вывод CLI при ручной проверке."""
        del format, args


def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8199
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"mock openai: http://127.0.0.1:{port}/v1", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
