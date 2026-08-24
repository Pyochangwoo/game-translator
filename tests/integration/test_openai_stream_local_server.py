from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

import game_translator.bootstrap.application as application_module
from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    ChatMessage,
    ChatRole,
)
from game_translator.application.use_cases import AiConnectionProbeStatus
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.infrastructure.ai.openai_stream import (
    OpenAiCompatibleStreamClient,
    StreamingChatCancelled,
)
from game_translator.infrastructure.ai.structured_codec import (
    PydanticStructuredOutputCodec,
)
from game_translator.infrastructure.config import AiProviderMode, AiSettings


class _StreamingHandler(BaseHTTPRequestHandler):
    request_payload: dict[str, object] | None = None
    request_headers: dict[str, str] | None = None

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        type(self).request_payload = json.loads(self.rfile.read(length))
        type(self).request_headers = {
            name.casefold(): value for name, value in self.headers.items()
        }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for content in ('{"regions":[', "]}"):
            event = {
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": content},
                    }
                ]
            }
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, format: str, *args: object) -> None:
        del format, args


class _HeaderStallHandler(BaseHTTPRequestHandler):
    started = Event()
    release = Event()
    request_count = 0

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        self.rfile.read(length)
        type(self).request_count += 1
        if type(self).request_count == 1:
            type(self).started.set()
            type(self).release.wait(timeout=5)
            return
        event = {
            "choices": [{"index": 0, "delta": {"content": '{"regions":[]}'}}]
        }
        body = f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


class _ProbeStreamingHandler(BaseHTTPRequestHandler):
    request_payload: dict[str, object] | None = None
    request_headers: dict[str, str] | None = None
    request_count = 0

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        type(self).request_payload = json.loads(self.rfile.read(length))
        type(self).request_headers = {
            name.casefold(): value for name, value in self.headers.items()
        }
        type(self).request_count += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        probe_output = "등불이 깜빡입니다."
        midpoint = len(probe_output) // 2
        for content in (probe_output[:midpoint], probe_output[midpoint:]):
            event = {
                "choices": [{"index": 0, "delta": {"content": content}}]
            }
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, format: str, *args: object) -> None:
        del format, args


class _BodyStallHandler(BaseHTTPRequestHandler):
    started = Event()
    release = Event()
    request_count = 0

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        self.rfile.read(length)
        type(self).request_count += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.flush()
        type(self).started.set()
        type(self).release.wait(timeout=5)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


def test_real_loopback_http_sse_stream_is_received_in_order() -> None:
    _StreamingHandler.request_payload = None
    _StreamingHandler.request_headers = None
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StreamingHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    correlation = TranslationCorrelation(
        "loopback-request",
        "loopback-capture",
        "loopback-session",
        TranslationStage.STAGE_1,
        (RegionSentenceCorrelation("dialogue", "sentence"),),
    )
    request = ChatCompletionRequest(
        correlation,
        (ChatMessage(ChatRole.USER, "Synthetic loopback stream."),),
        PydanticStructuredOutputCodec.stage1_json_schema(),
    )
    try:
        with OpenAiCompatibleStreamClient(
            chat_completions_url=(
                f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
            ),
            model="synthetic-no-model",
            timeout_seconds=5,
        ) as client:
            deltas = list(client.stream(request, is_cancelled=lambda: False))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert [delta.text for delta in deltas] == ['{"regions":[', "]}"]
    assert all(delta.correlation == correlation for delta in deltas)
    payload = _StreamingHandler.request_payload
    assert payload is not None
    assert payload["stream"] is True
    assert payload["n"] == 1
    assert payload["response_format"]["type"] == "json_schema"  # type: ignore[index]
    headers = _StreamingHandler.request_headers
    assert headers is not None
    assert "x-request-id" not in headers
    assert "authorization" not in headers
    wire_text = json.dumps(payload, ensure_ascii=False) + "\n" + json.dumps(headers)
    correlation_values = (
        correlation.request_id,
        correlation.capture_group_id,
        correlation.session_id,
        *(
            value
            for region in correlation.regions
            for value in (region.region_id, region.sentence_id, *region.item_ids)
        ),
    )
    assert all(value not in wire_text for value in correlation_values)


def test_cancel_interrupts_loopback_server_stalled_before_response_headers() -> None:
    _HeaderStallHandler.started.clear()
    _HeaderStallHandler.release.clear()
    _HeaderStallHandler.request_count = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HeaderStallHandler)
    server_thread = Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    correlation = TranslationCorrelation(
        "stalled-request",
        "stalled-capture",
        "stalled-session",
        TranslationStage.STAGE_1,
        (RegionSentenceCorrelation("dialogue", "stalled-sentence"),),
    )
    request = ChatCompletionRequest(
        correlation,
        (ChatMessage(ChatRole.USER, "PROMPT-SECRET"),),
        PydanticStructuredOutputCodec.stage1_json_schema(),
    )
    cancelled = Event()
    errors: list[BaseException] = []
    client = OpenAiCompatibleStreamClient(
        chat_completions_url=(
            f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
        ),
        model="synthetic-no-model",
        api_key="API-SECRET",
        timeout_seconds=5,
    )

    def consume() -> None:
        try:
            list(client.stream(request, is_cancelled=cancelled.is_set))
        except BaseException as error:
            errors.append(error)

    worker = Thread(target=consume)
    worker.start()
    next_result: list[str] = []
    try:
        assert _HeaderStallHandler.started.wait(timeout=1)
        cancelled.set()
        worker.join(timeout=1)
        cancelled.clear()
        next_result = [
            delta.text
            for delta in client.stream(request, is_cancelled=cancelled.is_set)
        ]
    finally:
        _HeaderStallHandler.release.set()
        worker.join(timeout=2)
        client.close()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=5)

    assert not worker.is_alive()
    assert len(errors) == 1
    assert isinstance(errors[0], StreamingChatCancelled)
    assert next_result == ['{"regions":[]}']
    assert "PROMPT-SECRET" not in str(errors[0])
    assert "API-SECRET" not in str(errors[0])


def test_bootstrap_probe_sends_fixed_rule_and_plain_source_without_schema() -> None:
    _ProbeStreamingHandler.request_payload = None
    _ProbeStreamingHandler.request_headers = None
    _ProbeStreamingHandler.request_count = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ProbeStreamingHandler)
    server_thread = Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    settings = AiSettings(
        provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
        chat_completions_url=(
            f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
        ),
        model="synthetic-probe-model",
        timeout_seconds=5.0,
    )
    try:
        result = application_module._probe_external_ai(settings, lambda: False)
        server_still_running = server_thread.is_alive()
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=5)

    assert result.status is AiConnectionProbeStatus.SUCCESS
    assert result.transport_succeeded
    assert result.plain_validation_succeeded
    assert result.delta_count == 2
    assert result.first_delta_ms is not None
    assert result.first_delta_ms <= result.stream_ms <= result.total_ms
    assert result.validation_ms <= result.total_ms
    assert server_still_running
    assert _ProbeStreamingHandler.request_count == 1
    payload = _ProbeStreamingHandler.request_payload
    assert payload is not None
    assert payload["model"] == "synthetic-probe-model"
    assert payload["stream"] is True
    assert payload["n"] == 1
    assert "response_format" not in payload
    headers = _ProbeStreamingHandler.request_headers
    assert headers is not None
    assert "x-request-id" not in headers
    assert "authorization" not in headers

    messages = payload["messages"]
    assert messages == [
        {
            "role": "system",
            "content": (
                "Translate English game dialogue into natural Korean. "
                "Return only the translation."
            ),
        },
        {"role": "user", "content": "The lantern flickers."},
    ]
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


def test_bootstrap_probe_cancels_while_waiting_for_response_headers() -> None:
    _assert_bootstrap_probe_cancels_stalled_request(_HeaderStallHandler)


def test_bootstrap_probe_cancels_while_waiting_for_response_body() -> None:
    _assert_bootstrap_probe_cancels_stalled_request(_BodyStallHandler)


def _assert_bootstrap_probe_cancels_stalled_request(
    handler: type[_HeaderStallHandler] | type[_BodyStallHandler],
) -> None:
    handler.started.clear()
    handler.release.clear()
    handler.request_count = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server_thread = Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    settings = AiSettings(
        provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
        chat_completions_url=(
            f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
        ),
        model="synthetic-stall-model",
        timeout_seconds=5.0,
    )
    cancelled = Event()
    results = []
    errors: list[BaseException] = []

    def run_probe() -> None:
        try:
            results.append(
                application_module._probe_external_ai(settings, cancelled.is_set)
            )
        except BaseException as error:
            errors.append(error)

    worker = Thread(target=run_probe)
    worker.start()
    server_still_running = False
    try:
        assert handler.started.wait(timeout=1)
        cancelled.set()
        worker.join(timeout=1)
        server_still_running = server_thread.is_alive()
    finally:
        handler.release.set()
        worker.join(timeout=2)
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=5)

    assert not worker.is_alive()
    assert errors == []
    assert len(results) == 1
    assert results[0].status is AiConnectionProbeStatus.CANCELLED
    assert handler.request_count == 1
    assert server_still_running
