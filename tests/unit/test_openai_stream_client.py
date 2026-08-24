from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import replace
from threading import Event, Thread

import httpx
import pytest

from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    ChatGenerationOptions,
    ChatMessage,
    ChatRole,
    ContextRequestProvenance,
    GlossaryRequestProvenance,
)
from game_translator.application.use_cases.translate_plain import TranslatePlain
from game_translator.domain.context import ContextResetReason
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.infrastructure.ai.openai_stream import (
    OpenAiCompatibleStreamClient,
    OpenAiTokenLimitField,
    StreamingChatCancelled,
    StreamingChatProtocolError,
    StreamingChatTransportError,
    StreamingChatTruncated,
)
from game_translator.infrastructure.ai.structured_codec import (
    PydanticStructuredOutputCodec,
)


def _request(*, prompt: str = "Translate this sentence.") -> ChatCompletionRequest:
    correlation = TranslationCorrelation(
        request_id="request-123",
        capture_group_id="capture-123",
        session_id="session-123",
        stage=TranslationStage.STAGE_1,
        regions=(RegionSentenceCorrelation("dialogue", "sentence-123"),),
    )
    return ChatCompletionRequest(
        correlation=correlation,
        messages=(
            ChatMessage(ChatRole.SYSTEM, "Return strict JSON."),
            ChatMessage(ChatRole.USER, prompt),
        ),
        json_schema=PydanticStructuredOutputCodec.stage1_json_schema(),
    )


def _sse(*events: str, done: bool = True) -> bytes:
    chunks = [f"data: {event}\n\n" for event in events]
    if done:
        chunks.append("data: [DONE]\n\n")
    return "".join(chunks).encode()


def _delta(content: object = None, **extra: object) -> str:
    delta = {**extra}
    if content is not None:
        delta["content"] = content
    return json.dumps({"choices": [{"index": 0, "delta": delta}]})


class TrackingStream(httpx.SyncByteStream):
    def __init__(self, chunks: tuple[bytes, ...]) -> None:
        self.chunks = chunks
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        yield from self.chunks

    def close(self) -> None:
        self.closed = True


class BlockingStream(httpx.SyncByteStream):
    def __init__(self) -> None:
        self.started = Event()
        self.released = Event()
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        self.started.set()
        self.released.wait(timeout=5)
        if not self.closed:
            yield b": still waiting without a complete event"

    def close(self) -> None:
        self.closed = True
        self.released.set()


def _client_for(
    body: bytes,
    *,
    status_code: int = 200,
    content_type: str = "text/event-stream",
    captured: list[httpx.Request] | None = None,
    token_limit_field: OpenAiTokenLimitField = (
        OpenAiTokenLimitField.MAX_COMPLETION_TOKENS
    ),
) -> OpenAiCompatibleStreamClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(request)
        return httpx.Response(
            status_code,
            headers={"Content-Type": content_type},
            content=body,
        )

    return OpenAiCompatibleStreamClient(
        chat_completions_url="http://127.0.0.1:8080/v1/chat/completions",
        model="eeve-test",
        api_key="top-secret-api-key",
        token_limit_field=token_limit_field,
        http_transport=httpx.MockTransport(handler),
    )


def test_client_sends_correlated_strict_stream_request_and_filters_noncontent() -> None:
    captured: list[httpx.Request] = []
    role = _delta(role="assistant")
    reasoning = _delta(reasoning_content="private chain of thought")
    empty = _delta("")
    usage = json.dumps({"choices": [], "usage": {"completion_tokens": 4}})
    client = _client_for(
        _sse(
            role,
            reasoning,
            empty,
            _delta('{"regions":'),
            _delta(" "),
            usage,
            _delta("[]}"),
        ),
        captured=captured,
    )
    request = _request()

    result = list(client.stream(request, is_cancelled=lambda: False))

    assert [delta.text for delta in result] == ['{"regions":', " []}"]
    assert all(delta.correlation is request.correlation for delta in result)
    sent = captured[0]
    payload = json.loads(sent.content)
    assert payload["stream"] is True
    assert payload["n"] == 1
    assert payload["messages"][1]["content"] == "Translate this sentence."
    assert payload["response_format"]["type"] == "json_schema"
    assert payload["response_format"]["json_schema"]["strict"] is True
    assert payload["response_format"]["json_schema"]["schema"] == request.json_schema
    assert set(payload) == {"model", "messages", "stream", "n", "response_format"}
    assert "x-request-id" not in sent.headers
    assert sent.headers["authorization"] == "Bearer top-secret-api-key"
    wire_text = "\n".join(
        (
            *(f"{name}: {value}" for name, value in sent.headers.multi_items()),
            sent.content.decode(),
        )
    )
    correlation_values = (
        request.correlation.request_id,
        request.correlation.capture_group_id,
        request.correlation.session_id,
        *(
            value
            for region in request.correlation.regions
            for value in (region.region_id, region.sentence_id, *region.item_ids)
        ),
    )
    assert all(value not in wire_text for value in correlation_values)
    client.close()


def test_header_unsafe_request_id_remains_local_only() -> None:
    captured: list[httpx.Request] = []
    client = _client_for(_sse(_delta("ok")), captured=captured)
    original = _request()
    local_correlation = replace(
        original.correlation,
        request_id="local request\r\nnot-an-http-header",
    )
    request = replace(original, correlation=local_correlation)

    result = list(client.stream(request, is_cancelled=lambda: False))

    assert [delta.text for delta in result] == ["ok"]
    assert all(delta.correlation is local_correlation for delta in result)
    assert "x-request-id" not in captured[0].headers
    assert local_correlation.request_id not in captured[0].content.decode()
    client.close()


def test_client_omits_response_format_for_plain_text_request() -> None:
    captured: list[httpx.Request] = []
    client = _client_for(
        _sse(_delta("등불이 깜빡인다.")),
        captured=captured,
    )
    structured = _request(prompt="The lantern flickers.")
    request = ChatCompletionRequest(
        correlation=structured.correlation,
        messages=structured.messages,
        json_schema=None,
    )

    result = list(client.stream(request, is_cancelled=lambda: False))

    assert [delta.text for delta in result] == ["등불이 깜빡인다."]
    payload = json.loads(captured[0].content)
    assert payload["messages"][1]["content"] == "The lantern flickers."
    assert "response_format" not in payload
    assert set(payload) == {"model", "messages", "stream", "n"}
    client.close()


def test_client_keeps_glossary_provenance_out_of_the_model_wire() -> None:
    captured: list[httpx.Request] = []
    client = _client_for(_sse(_delta("번역")), captured=captured)
    provenance = GlossaryRequestProvenance(
        glossary_id="private-glossary-id",
        profile_id="private-profile-id",
        glossary_version=7,
        normalization_version="NFKC_WS_CASE_V1",
        selection_fingerprint="f" * 64,
        truncated=True,
    )
    request = replace(
        _request(prompt="Mara waits."),
        json_schema=None,
        glossary_provenance=provenance,
    )

    result = list(client.stream(request, is_cancelled=lambda: False))

    assert [delta.text for delta in result] == ["번역"]
    payload = json.loads(captured[0].content)
    assert set(payload) == {"model", "messages", "stream", "n"}
    wire_text = captured[0].content.decode()
    for local_value in (
        provenance.glossary_id,
        provenance.profile_id,
        provenance.normalization_version,
        provenance.selection_fingerprint,
    ):
        assert local_value not in wire_text
    client.close()


def test_client_keeps_context_provenance_out_of_the_model_wire() -> None:
    captured: list[httpx.Request] = []
    client = _client_for(_sse(_delta("번역")), captured=captured)
    provenance = ContextRequestProvenance(
        profile_id="private-profile-id",
        session_id="private-session-id",
        policy_version="DIALOGUE_CONTEXT_V1",
        context_hash="e" * 64,
        selected_sentence_count=3,
        estimated_tokens=42,
        generation=7,
        reset_reason=ContextResetReason.SESSION_CHANGED,
    )
    request = replace(
        _request(prompt="Mara waits."),
        json_schema=None,
        context_provenance=provenance,
    )

    result = list(client.stream(request, is_cancelled=lambda: False))

    assert [delta.text for delta in result] == ["번역"]
    payload = json.loads(captured[0].content)
    assert set(payload) == {"model", "messages", "stream", "n"}
    wire_text = captured[0].content.decode()
    for local_value in (
        provenance.profile_id,
        provenance.session_id,
        provenance.policy_version,
        provenance.context_hash,
        provenance.reset_reason.value,
    ):
        assert local_value not in wire_text
    client.close()


@pytest.mark.parametrize(
    ("token_limit_field", "expected_key", "omitted_key"),
    [
        (
            OpenAiTokenLimitField.MAX_COMPLETION_TOKENS,
            "max_completion_tokens",
            "max_tokens",
        ),
        (
            OpenAiTokenLimitField.MAX_TOKENS,
            "max_tokens",
            "max_completion_tokens",
        ),
    ],
)
def test_client_maps_portable_generation_options_to_selected_wire_dialect(
    token_limit_field: OpenAiTokenLimitField,
    expected_key: str,
    omitted_key: str,
) -> None:
    captured: list[httpx.Request] = []
    client = _client_for(
        _sse(_delta("등불이 깜빡인다.")),
        captured=captured,
        token_limit_field=token_limit_field,
    )
    request = replace(
        _request(prompt="The lantern flickers."),
        json_schema=None,
        generation_options=ChatGenerationOptions(
            temperature=0.7,
            max_new_tokens=64,
        ),
    )

    result = list(client.stream(request, is_cancelled=lambda: False))

    assert [delta.text for delta in result] == ["등불이 깜빡인다."]
    payload = json.loads(captured[0].content)
    assert payload["temperature"] == 0.7
    assert payload[expected_key] == 64
    assert omitted_key not in payload
    assert "response_format" not in payload
    client.close()


def test_client_rejects_unvalidated_token_limit_field() -> None:
    with pytest.raises(TypeError, match="token_limit_field"):
        OpenAiCompatibleStreamClient(
            chat_completions_url="http://localhost:8080/v1/chat/completions",
            model="model",
            token_limit_field="max_tokens",  # type: ignore[arg-type]
        )


def test_client_fails_closed_when_provider_reports_output_limit() -> None:
    finish_event = json.dumps(
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {},
                    "finish_reason": "length",
                    "provider_output": "OUTPUT-SECRET",
                }
            ]
        }
    )
    client = _client_for(_sse(_delta("부분 번역"), finish_event))
    stream = client.stream(
        _request(prompt="PROMPT-SECRET"),
        is_cancelled=lambda: False,
    )

    assert next(stream).text == "부분 번역"
    with pytest.raises(StreamingChatTruncated) as captured:
        list(stream)

    message = str(captured.value)
    assert "PROMPT-SECRET" not in message
    assert "OUTPUT-SECRET" not in message
    assert "부분 번역" not in message
    assert "top-secret-api-key" not in message
    client.close()


def test_truncated_complete_looking_text_never_becomes_plain_result() -> None:
    finish_event = json.dumps(
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {},
                    "finish_reason": "length",
                }
            ]
        }
    )
    client = _client_for(_sse(_delta("등불이 깜빡인다."), finish_event))

    with pytest.raises(StreamingChatTruncated) as captured:
        TranslatePlain(client).execute(
            _request().correlation,
            "The lantern flickers. PROMPT-SECRET",
            is_cancelled=lambda: False,
        )

    assert "PROMPT-SECRET" not in str(captured.value)
    assert "등불이 깜빡인다." not in str(captured.value)
    client.close()


@pytest.mark.parametrize(
    ("body", "error_type"),
    [
        (_sse("not-json"), StreamingChatProtocolError),
        (_sse('{"choices": {}, "secret": "do-not-echo"}'), StreamingChatProtocolError),
        (_sse('{"error": {"message": "provider-secret"}}'), StreamingChatProtocolError),
        (_sse(_delta("partial"), done=False), StreamingChatProtocolError),
    ],
)
def test_client_fails_closed_for_malformed_error_or_early_eof(
    body: bytes,
    error_type: type[Exception],
) -> None:
    client = _client_for(body)

    with pytest.raises(error_type) as captured:
        list(client.stream(_request(prompt="PROMPT-SECRET"), is_cancelled=lambda: False))

    message = str(captured.value)
    assert "PROMPT-SECRET" not in message
    assert "provider-secret" not in message
    assert "do-not-echo" not in message
    assert "top-secret-api-key" not in message
    client.close()


def test_http_error_and_wrong_content_type_do_not_echo_response_or_secret() -> None:
    http_error = _client_for(
        b"PROMPT-SECRET top-secret-api-key",
        status_code=401,
        content_type="application/json",
    )
    with pytest.raises(StreamingChatTransportError) as captured:
        list(http_error.stream(_request(prompt="PROMPT-SECRET"), is_cancelled=lambda: False))
    assert "PROMPT-SECRET" not in str(captured.value)
    assert "top-secret-api-key" not in str(captured.value)
    assert "401" in str(captured.value)
    http_error.close()

    wrong_type = _client_for(b"{}", content_type="application/json")
    with pytest.raises(StreamingChatProtocolError, match="SSE"):
        list(wrong_type.stream(_request(), is_cancelled=lambda: False))
    wrong_type.close()


def test_size_limit_and_cancellation_close_the_stream_response() -> None:
    oversized = TrackingStream((_sse(_delta("too-large")),))
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            stream=oversized,
        )
    )
    client = OpenAiCompatibleStreamClient(
        chat_completions_url="http://localhost:8080/v1/chat/completions",
        model="model",
        max_stream_bytes=10,
        http_transport=transport,
    )
    with pytest.raises(StreamingChatProtocolError, match="size limit"):
        list(client.stream(_request(), is_cancelled=lambda: False))
    assert oversized.closed
    client.close()

    cancellable = TrackingStream((_sse(_delta("first"), _delta("second")),))
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            stream=cancellable,
        )
    )
    client = OpenAiCompatibleStreamClient(
        chat_completions_url="http://localhost:8080/v1/chat/completions",
        model="model",
        http_transport=transport,
    )
    cancelled = Event()
    stream = client.stream(_request(), is_cancelled=cancelled.is_set)
    assert next(stream).text == "first"
    cancelled.set()
    with pytest.raises(StreamingChatCancelled):
        list(stream)
    assert cancellable.closed
    client.close()


def test_cancellation_closes_a_blocked_response_without_waiting_for_sse_data() -> None:
    blocking = BlockingStream()
    cancelled = Event()
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            stream=blocking,
        )
    )
    client = OpenAiCompatibleStreamClient(
        chat_completions_url="http://localhost:8080/v1/chat/completions",
        model="model",
        http_transport=transport,
    )
    errors: list[BaseException] = []

    def consume() -> None:
        try:
            list(client.stream(_request(), is_cancelled=cancelled.is_set))
        except BaseException as error:
            errors.append(error)

    worker = Thread(target=consume)
    worker.start()
    assert blocking.started.wait(timeout=1)
    cancelled.set()
    worker.join(timeout=1)

    assert not worker.is_alive()
    assert blocking.closed
    assert len(errors) == 1
    assert isinstance(errors[0], StreamingChatCancelled)
    client.close()


def test_close_prevents_a_previously_created_lazy_stream_from_sending() -> None:
    requests: list[httpx.Request] = []
    transport = httpx.MockTransport(
        lambda request: requests.append(request)
        or httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_sse(_delta("{}")),
        )
    )
    client = OpenAiCompatibleStreamClient(
        chat_completions_url="http://localhost:8080/v1/chat/completions",
        model="model",
        http_transport=transport,
    )
    pending_stream = client.stream(_request(), is_cancelled=lambda: False)

    client.close()

    with pytest.raises(RuntimeError, match="closed"):
        list(pending_stream)
    assert requests == []


def test_close_interrupts_an_active_response_and_leaves_no_worker() -> None:
    blocking = BlockingStream()
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            stream=blocking,
        )
    )
    client = OpenAiCompatibleStreamClient(
        chat_completions_url="http://localhost:8080/v1/chat/completions",
        model="model",
        http_transport=transport,
    )
    errors: list[BaseException] = []

    def consume() -> None:
        try:
            list(client.stream(_request(), is_cancelled=lambda: False))
        except BaseException as error:
            errors.append(error)

    worker = Thread(target=consume)
    worker.start()
    assert blocking.started.wait(timeout=1)

    client.close()
    worker.join(timeout=1)

    assert not worker.is_alive()
    assert blocking.closed
    assert len(errors) == 1
    assert isinstance(errors[0], StreamingChatProtocolError)


@pytest.mark.parametrize("resume_after_close", [False, True])
def test_close_stops_cancellation_worker_while_generator_is_paused_at_yield(
    resume_after_close: bool,
) -> None:
    response_stream = TrackingStream((_sse(_delta("first")),))
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            stream=response_stream,
        )
    )
    client = OpenAiCompatibleStreamClient(
        chat_completions_url="http://localhost:8080/v1/chat/completions",
        model="model",
        http_transport=transport,
    )
    existing_workers = {
        worker for worker in threading.enumerate() if worker.name == "ai-stream-cancellation"
    }
    stream = client.stream(_request(), is_cancelled=lambda: False)
    assert next(stream).text == "first"
    request_workers = {
        worker for worker in threading.enumerate() if worker.name == "ai-stream-cancellation"
    } - existing_workers
    assert len(request_workers) == 1

    client.close()
    worker = request_workers.pop()
    worker.join(timeout=1)

    assert response_stream.closed
    assert not worker.is_alive()
    if resume_after_close:
        with pytest.raises(StreamingChatProtocolError, match="closed"):
            list(stream)
    else:
        stream.close()
    client.close()


def test_pre_cancel_does_not_open_request_and_client_close_is_idempotent() -> None:
    requests: list[httpx.Request] = []
    transport = httpx.MockTransport(
        lambda request: requests.append(request) or httpx.Response(500)
    )
    client = OpenAiCompatibleStreamClient(
        chat_completions_url="http://localhost:8080/v1/chat/completions",
        model="model",
        http_transport=transport,
    )
    with pytest.raises(StreamingChatCancelled):
        list(client.stream(_request(), is_cancelled=lambda: True))
    assert requests == []
    client.close()
    client.close()
    with pytest.raises(RuntimeError, match="closed"):
        client.stream(_request(), is_cancelled=lambda: False)


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), float("-inf")])
def test_client_rejects_nonfinite_timeout(timeout: float) -> None:
    with pytest.raises(ValueError, match="finite and positive"):
        OpenAiCompatibleStreamClient(
            chat_completions_url="http://localhost:8080/v1/chat/completions",
            model="model",
            timeout_seconds=timeout,
        )


def test_owned_client_disables_environment_proxy_inheritance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_client = httpx.Client
    options: dict[str, object] = {}

    def create_client(**kwargs: object) -> httpx.Client:
        options.update(kwargs)
        return original_client(
            transport=httpx.MockTransport(lambda request: httpx.Response(500)),
            **kwargs,
        )

    monkeypatch.setattr(
        "game_translator.infrastructure.ai.openai_stream.httpx.Client",
        create_client,
    )
    client = OpenAiCompatibleStreamClient(
        chat_completions_url="http://127.0.0.1:8080/v1/chat/completions",
        model="model",
    )

    assert options["trust_env"] is False
    client.close()
