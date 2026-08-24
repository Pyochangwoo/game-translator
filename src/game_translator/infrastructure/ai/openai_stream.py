from __future__ import annotations

import codecs
import json
import math
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from enum import StrEnum
from threading import Event, Lock, RLock, Thread, current_thread
from urllib.parse import urlsplit

import httpx

from game_translator.application.ports.translation import ChatCompletionRequest
from game_translator.domain.translation import TextDelta, TranslationError

_CANCELLATION_POLL_SECONDS = 0.01
_CANCELLATION_JOIN_SECONDS = 0.2


class StreamingChatError(TranslationError):
    """Base error for an OpenAI-compatible streaming request."""


class StreamingChatCancelled(StreamingChatError):
    """The caller cancelled a streaming request."""


class StreamingChatProtocolError(StreamingChatError):
    """The provider returned a malformed or incomplete SSE stream."""


class StreamingChatTruncated(StreamingChatProtocolError):
    """The provider stopped because the configured output limit was reached."""


class StreamingChatTransportError(StreamingChatError):
    """The provider could not be reached or returned an HTTP failure."""


class OpenAiTokenLimitField(StrEnum):
    """Wire field used by an OpenAI-compatible provider for output limits."""

    MAX_COMPLETION_TOKENS = "max_completion_tokens"
    MAX_TOKENS = "max_tokens"


class _RequestControl:
    """Own the close handles for exactly one in-flight HTTP request."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._closed = False
        self._closeables: list[object] = []
        self._stop_callbacks: list[Callable[[], None]] = []

    def attach(self, closeable: object) -> None:
        close = getattr(closeable, "close", None)
        if not callable(close):
            return
        with self._lock:
            close_now = self._closed
            if not close_now:
                self._closeables.append(closeable)
        if close_now:
            with suppress(Exception):
                close()

    def attach_stop_callback(self, callback: Callable[[], None]) -> None:
        if not callable(callback):
            raise TypeError("callback must be callable.")
        with self._lock:
            close_now = self._closed
            if not close_now:
                self._stop_callbacks.append(callback)
        if close_now:
            with suppress(Exception):
                callback()

    def trace(self, event_name: str, info: Mapping[str, object]) -> None:
        if not event_name.endswith(
            (
                ".connect_tcp.complete",
                ".connect_unix_socket.complete",
                ".start_tls.complete",
            )
        ):
            return
        network_stream = info.get("return_value")
        if network_stream is not None:
            self.attach(network_stream)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            stop_callbacks = tuple(self._stop_callbacks)
            self._stop_callbacks.clear()
            closeables = tuple(reversed(self._closeables))
            self._closeables.clear()
        for callback in stop_callbacks:
            with suppress(Exception):
                callback()
        for closeable in closeables:
            close = getattr(closeable, "close", None)
            if callable(close):
                with suppress(Exception):
                    close()


class _CancellationMonitor:
    def __init__(
        self,
        callback: Callable[[], bool],
        close_request: Callable[[], None],
    ) -> None:
        self._callback = callback
        self._close_request = close_request
        self._stop = Event()
        self._cancelled = Event()
        self._failed = Event()
        self._callback_lock = Lock()
        self._start_lock = Lock()
        self._started = False
        self._thread = Thread(
            target=self._run,
            name="ai-stream-cancellation",
            daemon=True,
        )

    def start(self) -> None:
        with self._start_lock:
            if self._stop.is_set():
                return
            self._thread.start()
            self._started = True

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.check_now()
            except StreamingChatError:
                return
            self._stop.wait(_CANCELLATION_POLL_SECONDS)

    def check_now(self) -> None:
        self.raise_if_stopped()
        try:
            with self._callback_lock:
                cancelled = self._callback()
        except Exception:
            self._failed.set()
            self._close_request_quietly()
            raise StreamingChatProtocolError("AI cancellation check failed.") from None
        if cancelled:
            self._cancelled.set()
            self._close_request_quietly()
            raise StreamingChatCancelled("AI streaming request was cancelled.")

    def _close_request_quietly(self) -> None:
        with suppress(Exception):
            self._close_request()

    def raise_if_stopped(self) -> None:
        if self._failed.is_set():
            raise StreamingChatProtocolError("AI cancellation check failed.")
        if self._cancelled.is_set():
            raise StreamingChatCancelled("AI streaming request was cancelled.")
        if self._stop.is_set():
            raise StreamingChatProtocolError("AI streaming request was closed.")

    def stop(self) -> None:
        self._stop.set()
        with self._start_lock:
            started = self._started
        if started and current_thread() is not self._thread:
            self._thread.join(timeout=_CANCELLATION_JOIN_SECONDS)


def _validate_url(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("chat_completions_url must be a non-empty string.")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("chat_completions_url must be an absolute HTTP(S) URL.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("chat_completions_url must not contain credentials, query, or fragment.")
    return value


def _positive_number(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field_name} must be a number.")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0:
        raise ValueError(f"{field_name} must be finite and positive.")
    return numeric


def _reject_duplicate_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_nonfinite(value: str) -> object:
    del value
    raise ValueError("non-finite number")


def _load_event_payload(data: str) -> Mapping[str, object]:
    try:
        payload = json.loads(
            data,
            object_pairs_hook=_reject_duplicate_pairs,
            parse_constant=_reject_nonfinite,
        )
    except (json.JSONDecodeError, UnicodeError, ValueError, RecursionError):
        raise StreamingChatProtocolError("AI provider returned malformed SSE JSON.") from None
    if not isinstance(payload, Mapping):
        raise StreamingChatProtocolError("AI provider returned a non-object SSE payload.")
    return payload


def _iter_sse_data(
    response: httpx.Response,
    *,
    max_stream_bytes: int,
    check_cancelled: Callable[[], None],
) -> Iterator[str]:
    data_lines: list[str] = []
    total_bytes = 0

    def bounded_lines() -> Iterator[str]:
        nonlocal total_bytes
        decoder = codecs.getincrementaldecoder("utf-8-sig")(errors="strict")
        buffer = ""
        for chunk in response.iter_bytes():
            check_cancelled()
            total_bytes += len(chunk)
            if total_bytes > max_stream_bytes:
                raise StreamingChatProtocolError(
                    "AI provider stream exceeded the size limit."
                )
            buffer += decoder.decode(chunk)
            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                yield line.removesuffix("\r")
        buffer += decoder.decode(b"", final=True)
        if buffer:
            yield buffer.removesuffix("\r")

    try:
        for line in bounded_lines():
            if not line:
                if data_lines:
                    yield "\n".join(data_lines)
                    data_lines.clear()
                continue
            if line.startswith(":"):
                continue
            field, separator, value = line.partition(":")
            if not separator or field != "data":
                continue
            data_lines.append(value[1:] if value.startswith(" ") else value)
    except StreamingChatError:
        raise
    except httpx.HTTPError:
        raise StreamingChatTransportError("AI provider stream failed.") from None
    except (UnicodeError, ValueError):
        raise StreamingChatProtocolError("AI provider returned malformed SSE data.") from None
    if data_lines:
        yield "\n".join(data_lines)


def _content_delta(payload: Mapping[str, object]) -> str | None:
    if "error" in payload:
        raise StreamingChatProtocolError("AI provider returned an error event.")
    choices = payload.get("choices")
    if choices is None:
        if "usage" in payload:
            return None
        raise StreamingChatProtocolError("AI provider SSE payload is missing choices.")
    if not isinstance(choices, list):
        raise StreamingChatProtocolError("AI provider choices must be an array.")
    if not choices:
        return None
    if len(choices) != 1 or not isinstance(choices[0], Mapping):
        raise StreamingChatProtocolError("AI provider returned invalid choices.")
    choice = choices[0]
    index = choice.get("index")
    if isinstance(index, bool) or index != 0:
        raise StreamingChatProtocolError("AI provider returned an unexpected choice index.")
    finish_reason = choice.get("finish_reason")
    if finish_reason is not None and not isinstance(finish_reason, str):
        raise StreamingChatProtocolError(
            "AI provider finish reason must be text or null."
        )
    if finish_reason == "length":
        raise StreamingChatTruncated(
            "AI provider stopped at the configured output token limit."
        )
    delta = choice.get("delta")
    if not isinstance(delta, Mapping):
        raise StreamingChatProtocolError("AI provider choice is missing a delta object.")
    content = delta.get("content")
    if content is None or content == "":
        return None
    if not isinstance(content, str):
        raise StreamingChatProtocolError("AI provider delta content must be text.")
    return content


class OpenAiCompatibleStreamClient:
    """Synchronous, correlated OpenAI-compatible chat-completions SSE client."""

    def __init__(
        self,
        *,
        chat_completions_url: str,
        model: str,
        api_key: str | None = None,
        timeout_seconds: float = 60.0,
        max_stream_bytes: int = 4 * 1024 * 1024,
        token_limit_field: OpenAiTokenLimitField = (
            OpenAiTokenLimitField.MAX_COMPLETION_TOKENS
        ),
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url = _validate_url(chat_completions_url)
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model must be a non-empty string.")
        if api_key is not None and (not isinstance(api_key, str) or not api_key.strip()):
            raise ValueError("api_key must be a non-empty string or None.")
        if isinstance(max_stream_bytes, bool) or not isinstance(max_stream_bytes, int):
            raise TypeError("max_stream_bytes must be an integer.")
        if max_stream_bytes <= 0:
            raise ValueError("max_stream_bytes must be positive.")
        if not isinstance(token_limit_field, OpenAiTokenLimitField):
            raise TypeError("token_limit_field must be OpenAiTokenLimitField.")
        if http_transport is not None and not isinstance(
            http_transport, httpx.BaseTransport
        ):
            raise TypeError("http_transport must be an httpx.BaseTransport or None.")
        self._model = model
        self._api_key = api_key
        self._timeout_seconds = _positive_number(timeout_seconds, "timeout_seconds")
        self._max_stream_bytes = max_stream_bytes
        self._token_limit_field = token_limit_field
        client_options: dict[str, object] = {"trust_env": False}
        if http_transport is None:
            client_options["limits"] = httpx.Limits(max_keepalive_connections=0)
        else:
            client_options["transport"] = http_transport
        self._client = httpx.Client(**client_options)
        self._closed = False
        self._active_requests: set[_RequestControl] = set()
        self._lock = RLock()

    def stream(
        self,
        request: ChatCompletionRequest,
        *,
        is_cancelled: Callable[[], bool],
    ) -> Iterator[TextDelta]:
        if not isinstance(request, ChatCompletionRequest):
            raise TypeError("request must be ChatCompletionRequest.")
        if not callable(is_cancelled):
            raise TypeError("is_cancelled must be callable.")
        with self._lock:
            if self._closed:
                raise RuntimeError("OpenAI-compatible stream client is closed.")
        return self._stream_response(request, is_cancelled=is_cancelled)

    def _stream_response(
        self,
        request: ChatCompletionRequest,
        *,
        is_cancelled: Callable[[], bool],
    ) -> Iterator[TextDelta]:
        control = self._register_request()
        monitor = _CancellationMonitor(is_cancelled, control.close)
        control.attach_stop_callback(monitor.stop)
        headers = {
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
        }
        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload: dict[str, object] = {
            "model": self._model,
            "messages": [
                {"role": message.role.value, "content": message.content}
                for message in request.messages
            ],
            "stream": True,
            "n": 1,
        }
        generation_options = request.generation_options
        if generation_options is not None:
            if generation_options.temperature is not None:
                payload["temperature"] = generation_options.temperature
            if generation_options.max_new_tokens is not None:
                payload[self._token_limit_field.value] = (
                    generation_options.max_new_tokens
                )
        if request.json_schema is not None:
            schema_name = request.correlation.stage.value.lower() + "_response"
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": True,
                    "schema": dict(request.json_schema),
                },
            }
        seen_done = False
        pending_whitespace = ""
        try:
            monitor.start()
            monitor.check_now()
            try:
                stream_context = self._client.stream(
                    "POST",
                    self._url,
                    headers=headers,
                    json=payload,
                    timeout=self._timeout_seconds,
                    extensions={"trace": control.trace},
                )
            except (httpx.HTTPError, RuntimeError, TypeError, ValueError):
                raise StreamingChatTransportError(
                    "AI provider request could not be created."
                ) from None
            with stream_context as response:
                control.attach(response)
                monitor.raise_if_stopped()
                if response.status_code < 200 or response.status_code >= 300:
                    raise StreamingChatTransportError(
                        f"AI provider returned HTTP {response.status_code}."
                    )
                content_type = response.headers.get("content-type", "")
                if not content_type.lower().startswith("text/event-stream"):
                    raise StreamingChatProtocolError(
                        "AI provider did not return an SSE response."
                    )
                for data in _iter_sse_data(
                    response,
                    max_stream_bytes=self._max_stream_bytes,
                    check_cancelled=monitor.check_now,
                ):
                    monitor.check_now()
                    if data.strip() == "[DONE]":
                        seen_done = True
                        break
                    if not data:
                        continue
                    content = _content_delta(_load_event_payload(data))
                    if content is None:
                        continue
                    if not content.strip():
                        pending_whitespace += content
                        continue
                    combined = pending_whitespace + content
                    pending_whitespace = ""
                    yield TextDelta(correlation=request.correlation, text=combined)
                monitor.raise_if_stopped()
        except BaseException as error:
            if isinstance(error, GeneratorExit):
                raise
            monitor.raise_if_stopped()
            if isinstance(error, StreamingChatError):
                raise
            if isinstance(error, httpx.HTTPError):
                raise StreamingChatTransportError(
                    "AI provider request failed."
                ) from None
            if isinstance(error, (RuntimeError, TypeError, ValueError)):
                raise StreamingChatProtocolError(
                    "AI provider stream was invalid."
                ) from None
            raise
        finally:
            control.close()
            monitor.stop()
            self._unregister_request(control)
        if not seen_done:
            raise StreamingChatProtocolError("AI provider stream ended before [DONE].")

    def _register_request(self) -> _RequestControl:
        with self._lock:
            if self._closed:
                raise RuntimeError("OpenAI-compatible stream client is closed.")
            control = _RequestControl()
            self._active_requests.add(control)
            return control

    def _unregister_request(self, control: _RequestControl) -> None:
        with self._lock:
            self._active_requests.discard(control)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            active_requests = tuple(self._active_requests)
        for control in active_requests:
            control.close()
        self._client.close()

    def __enter__(self) -> OpenAiCompatibleStreamClient:
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        del exc_type, exc_value, traceback
        self.close()


__all__ = [
    "OpenAiCompatibleStreamClient",
    "OpenAiTokenLimitField",
    "StreamingChatCancelled",
    "StreamingChatError",
    "StreamingChatProtocolError",
    "StreamingChatTransportError",
    "StreamingChatTruncated",
]
