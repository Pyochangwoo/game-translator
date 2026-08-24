from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from game_translator.application.use_cases.probe_ai_connection import (
    AiConnectionProbeStatus,
    ProbeAiConnection,
)
from game_translator.application.use_cases.translate_plain import (
    PLAIN_TRANSLATION_SYSTEM_MESSAGE,
)
from game_translator.infrastructure.ai.openai_stream import (
    OpenAiCompatibleStreamClient,
)


class _ProbeHandler(BaseHTTPRequestHandler):
    payload: dict[str, object] | None = None
    headers_received: dict[str, str] | None = None

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        type(self).payload = json.loads(self.rfile.read(length))
        type(self).headers_received = {
            name.casefold(): value for name, value in self.headers.items()
        }
        output = "등불이 깜빡인다."
        midpoint = len(output) // 2
        body = b""
        for chunk in (output[:midpoint], output[midpoint:]):
            event = {"choices": [{"index": 0, "delta": {"content": chunk}}]}
            body += f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode()
        body += b"data: [DONE]\n\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


def test_probe_completes_real_loopback_sse_and_plain_validation() -> None:
    _ProbeHandler.payload = None
    _ProbeHandler.headers_received = None
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ProbeHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with OpenAiCompatibleStreamClient(
            chat_completions_url=(
                f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
            ),
            model="synthetic-probe-model",
            timeout_seconds=5,
        ) as client:
            result = ProbeAiConnection(client).execute(is_cancelled=lambda: False)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert result.status is AiConnectionProbeStatus.SUCCESS
    assert result.transport_succeeded
    assert result.plain_validation_succeeded
    assert result.delta_count == 2
    assert result.first_delta_ms is not None
    payload = _ProbeHandler.payload
    assert payload is not None
    assert payload["stream"] is True
    assert payload["n"] == 1
    assert payload["temperature"] == 0.7
    assert payload["max_completion_tokens"] == 64
    assert "max_tokens" not in payload
    assert "response_format" not in payload
    assert payload["messages"] == [
        {"role": "system", "content": PLAIN_TRANSLATION_SYSTEM_MESSAGE},
        {"role": "user", "content": "The lantern flickers."},
    ]
    headers = _ProbeHandler.headers_received
    assert headers is not None
    assert "x-request-id" not in headers
    assert "authorization" not in headers
    wire_text = json.dumps(payload, ensure_ascii=False) + "\n" + json.dumps(headers)
    for forbidden in (
        "ai-probe",
        "region_id",
        "request_id",
        "capture_group_id",
        "session_id",
        "sentence_id",
    ):
        assert forbidden not in wire_text.casefold()
