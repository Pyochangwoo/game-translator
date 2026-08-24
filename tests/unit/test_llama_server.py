from __future__ import annotations

import os
import socket
import subprocess
from pathlib import Path
from threading import Event, Thread

import httpx
import pytest

from game_translator.infrastructure.ai import llama_server as llama_server_module
from game_translator.infrastructure.ai.llama_server import (
    LlamaServer,
    LlamaServerConfig,
    LlamaServerConfigurationError,
    LlamaServerError,
    LlamaServerStartupError,
    _process_owns_listening_port,
)


class FakeHandle:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeProcess:
    def __init__(
        self,
        *,
        return_code: int | None = None,
        wait_times_out: bool = False,
        wait_always_times_out: bool = False,
    ) -> None:
        self.return_code = return_code
        self.wait_times_out = wait_times_out
        self.wait_always_times_out = wait_always_times_out
        self.terminated = False
        self.killed = False
        self.wait_calls: list[float] = []
        self.stdin = FakeHandle()
        self.stdout = FakeHandle()
        self.stderr = FakeHandle()

    def poll(self) -> int | None:
        return self.return_code

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float) -> int:
        self.wait_calls.append(timeout)
        if self.wait_always_times_out or self.wait_times_out:
            self.wait_times_out = False
            raise subprocess.TimeoutExpired("llama-server", timeout)
        self.return_code = 0
        return 0


def _accept_fake_process_port_ownership(
    process: object,
    host: str,
    port: int,
) -> bool:
    del process, host, port
    return True


@pytest.fixture(autouse=True)
def _use_fake_process_port_ownership(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        llama_server_module,
        "_process_owns_listening_port",
        _accept_fake_process_port_ownership,
    )


def _unused_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _config(tmp_path: Path, **overrides: object) -> LlamaServerConfig:
    executable = tmp_path / "llama-server.exe"
    model = tmp_path / "eeve.gguf"
    template = tmp_path / "chat-template.jinja"
    executable.write_bytes(b"fake executable")
    model.write_bytes(b"fake model")
    template.write_text("{{ messages }}", encoding="utf-8")
    values: dict[str, object] = {
        "executable_path": executable,
        "model_path": model,
        "model_alias": "game-translator-rosetta-4b",
        "chat_template_path": template,
        "enable_jinja": True,
        "reasoning_mode": "off",
        "flash_attention": "on",
        "host": "127.0.0.1",
        "port": _unused_loopback_port(),
        "context_size": 4096,
        "gpu_layers": 35,
        "parallel_slots": 2,
        "batch_size": 256,
        "threads": 6,
        "startup_timeout_seconds": 1.0,
        "health_timeout_seconds": 0.1,
        "health_poll_interval_seconds": 0.01,
        "shutdown_timeout_seconds": 0.2,
    }
    values.update(overrides)
    return LlamaServerConfig(**values)  # type: ignore[arg-type]


def _health_transport(
    statuses: list[int | tuple[int, bytes]],
    requests: list[httpx.Request],
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        item = statuses.pop(0) if len(statuses) > 1 else statuses[0]
        if isinstance(item, tuple):
            status, content = item
        else:
            status = item
            content = b'{"status":"ok"}' if status == 200 else b'{"status":"loading"}'
        return httpx.Response(status, content=content)

    return httpx.MockTransport(handler)


def test_start_uses_explicit_safe_command_retries_503_and_is_idempotent(
    tmp_path: Path,
) -> None:
    process = FakeProcess()
    process_calls: list[tuple[list[str], dict[str, object]]] = []
    health_requests: list[httpx.Request] = []
    http_transport = _health_transport([503, 200], health_requests)

    def create_process(command: list[str], **kwargs: object) -> FakeProcess:
        process_calls.append((command, kwargs))
        return process

    sleeps: list[float] = []
    config = _config(tmp_path)
    server = LlamaServer(
        config,
        process_factory=create_process,
        http_transport=http_transport,
        sleep=sleeps.append,
    )

    assert server.start() == config.base_url
    assert server.start() == config.base_url
    assert server.is_running and server.is_ready
    assert len(process_calls) == 1
    command, options = process_calls[0]
    assert command == list(config.command())
    assert command == [
        str(config.executable_path),
        "--model",
        str(config.model_path),
        "--alias",
        "game-translator-rosetta-4b",
        "--host",
        "127.0.0.1",
        "--port",
        str(config.port),
        "--ctx-size",
        "4096",
        "--n-gpu-layers",
        "35",
        "--parallel",
        "2",
        "--batch-size",
        "256",
        "--threads",
        "6",
        "--flash-attn",
        "on",
        "--jinja",
        "--chat-template-file",
        str(config.chat_template_path),
        "--reasoning",
        "off",
        "--no-webui",
    ]
    assert options["shell"] is False
    assert options["cwd"] == str(config.executable_path.parent)
    assert options["stdin"] == subprocess.DEVNULL
    assert options["stdout"] == subprocess.DEVNULL
    assert options["stderr"] == subprocess.DEVNULL
    assert options["close_fds"] is True
    assert [request.url.path for request in health_requests] == ["/health", "/health"]
    assert sleeps and sleeps[0] <= config.health_poll_interval_seconds

    server.stop()
    assert process.terminated and not process.killed
    assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    server.stop()
    server.close()
    server.close()


@pytest.mark.parametrize("missing", ["executable", "model", "template"])
def test_start_rejects_missing_executable_model_or_template_before_spawning(
    tmp_path: Path,
    missing: str,
) -> None:
    config = _config(tmp_path)
    targets = {
        "executable": config.executable_path,
        "model": config.model_path,
        "template": config.chat_template_path,
    }
    target = targets[missing]
    assert target is not None
    target.unlink()
    spawned: list[list[str]] = []
    server = LlamaServer(
        config,
        process_factory=lambda command, **kwargs: spawned.append(command),
        http_transport=_health_transport([200], []),
    )

    with pytest.raises(LlamaServerConfigurationError):
        server.start()

    assert spawned == []
    server.close()


def test_early_exit_and_unexpected_health_status_cleanup_owned_process(
    tmp_path: Path,
) -> None:
    early = FakeProcess(return_code=7)
    http_transport = _health_transport([200], [])
    server = LlamaServer(
        _config(tmp_path),
        process_factory=lambda command, **kwargs: early,
        http_transport=http_transport,
    )
    with pytest.raises(LlamaServerStartupError, match="exit code 7"):
        server.start()
    assert not early.terminated
    assert early.stdin.closed and early.stdout.closed and early.stderr.closed
    assert not server.is_running
    server.close()


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (b"not-json", "malformed JSON"),
        (b'{"status":"loading"}', "not ready"),
        (b'{"status":"ok","status":"loading"}', "malformed JSON"),
        (b'{"ready":true}', "invalid status payload"),
        (b"{" + b'\"padding\":\"' + (b"x" * 4096) + b'\"}', "size limit"),
    ],
)
def test_http_200_requires_bounded_exact_ok_health_payload(
    tmp_path: Path,
    body: bytes,
    message: str,
) -> None:
    process = FakeProcess()
    http_transport = _health_transport([(200, body)], [])
    server = LlamaServer(
        _config(tmp_path),
        process_factory=lambda command, **kwargs: process,
        http_transport=http_transport,
    )

    with pytest.raises(LlamaServerStartupError, match=message):
        server.start()

    assert process.terminated
    assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    server.close()

    failed_health = FakeProcess()
    http_transport = _health_transport([500], [])
    server = LlamaServer(
        _config(tmp_path),
        process_factory=lambda command, **kwargs: failed_health,
        http_transport=http_transport,
    )
    with pytest.raises(LlamaServerStartupError, match="HTTP 500"):
        server.start()
    assert failed_health.terminated
    assert failed_health.stdin.closed
    server.close()


def test_health_body_cannot_slow_drip_past_the_startup_deadline(
    tmp_path: Path,
) -> None:
    class ManualClock:
        def __init__(self) -> None:
            self.now = 0.0

        def __call__(self) -> float:
            return self.now

    class SlowHealthStream(httpx.SyncByteStream):
        def __init__(self, clock: ManualClock) -> None:
            self.clock = clock
            self.yield_count = 0
            self.closed = False

        def __iter__(self):
            for byte in b'{"status":"ok"}':
                self.clock.now += 0.06
                self.yield_count += 1
                yield bytes((byte,))

        def close(self) -> None:
            self.closed = True

    clock = ManualClock()
    stream = SlowHealthStream(clock)
    http_transport = httpx.MockTransport(
        lambda request: httpx.Response(200, stream=stream)
    )
    process = FakeProcess()
    server = LlamaServer(
        _config(
            tmp_path,
            startup_timeout_seconds=0.1,
            health_timeout_seconds=0.5,
        ),
        process_factory=lambda command, **kwargs: process,
        http_transport=http_transport,
        monotonic=clock,
        sleep=lambda seconds: None,
    )

    with pytest.raises(LlamaServerStartupError, match="timed out"):
        server.start()

    assert stream.yield_count == 2
    assert stream.closed
    assert process.terminated
    assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    server.close()


def test_health_timeout_terminates_then_kills_and_closes_handles(tmp_path: Path) -> None:
    process = FakeProcess(wait_times_out=True)
    http_transport = _health_transport([503], [])
    ticks = iter((0.0, 2.0))
    server = LlamaServer(
        _config(tmp_path, startup_timeout_seconds=1.0),
        process_factory=lambda command, **kwargs: process,
        http_transport=http_transport,
        monotonic=ticks.__next__,
        sleep=lambda seconds: None,
    )

    with pytest.raises(LlamaServerStartupError, match="timed out"):
        server.start()

    assert process.terminated and process.killed
    assert len(process.wait_calls) == 2
    assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    server.close()


def test_request_cancellation_interrupts_startup_and_cleans_process(tmp_path: Path) -> None:
    process = FakeProcess()
    checks = 0

    def is_cancelled() -> bool:
        nonlocal checks
        checks += 1
        return checks >= 4

    server = LlamaServer(
        _config(tmp_path),
        process_factory=lambda command, **kwargs: process,
        http_transport=_health_transport([503], []),
    )

    with pytest.raises(LlamaServerStartupError, match="cancelled"):
        server.start(is_cancelled=is_cancelled)

    assert process.terminated
    assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    server.close()


def test_close_is_bounded_final_and_closes_owned_http_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeProcess()
    owned_client = httpx.Client(transport=_health_transport([200], []))
    monkeypatch.setattr(
        "game_translator.infrastructure.ai.llama_server.httpx.Client",
        lambda **kwargs: owned_client,
    )
    server = LlamaServer(
        _config(tmp_path),
        process_factory=lambda command, **kwargs: process,
    )
    server.start()

    assert not owned_client.is_closed

    server.close()
    server.close()

    assert owned_client.is_closed
    assert process.terminated
    with pytest.raises(LlamaServerError, match="closed"):
        server.start()


def test_owned_http_client_disables_environment_proxy_inheritance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_client = httpx.Client
    http_transport = _health_transport([200], [])
    created_clients: list[httpx.Client] = []
    options: dict[str, object] = {}

    def create_client(**kwargs: object) -> httpx.Client:
        options.update(kwargs)
        client = original_client(**kwargs)
        created_clients.append(client)
        return client

    monkeypatch.setattr(
        "game_translator.infrastructure.ai.llama_server.httpx.Client",
        create_client,
    )
    server = LlamaServer(_config(tmp_path), http_transport=http_transport)

    assert options["trust_env"] is False
    assert options["transport"] is http_transport
    server.close()
    assert created_clients[0].is_closed


def test_context_entry_failure_closes_owned_http_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _config(tmp_path)
    config.model_path.unlink()
    owned_client = httpx.Client(transport=_health_transport([200], []))
    monkeypatch.setattr(
        "game_translator.infrastructure.ai.llama_server.httpx.Client",
        lambda **kwargs: owned_client,
    )

    with pytest.raises(LlamaServerConfigurationError), LlamaServer(config):
        raise AssertionError("context body must not run")

    assert owned_client.is_closed


def test_start_rejects_an_already_listening_port_before_spawning(tmp_path: Path) -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    spawned: list[list[str]] = []
    http_transport = _health_transport([200], [])
    server = LlamaServer(
        _config(tmp_path, port=port),
        process_factory=lambda command, **kwargs: spawned.append(command),
        http_transport=http_transport,
    )
    try:
        with pytest.raises(LlamaServerStartupError, match="already in use"):
            server.start()
    finally:
        listener.close()
        server.close()

    assert spawned == []


def test_ready_response_is_rejected_when_child_exits_immediately_afterward(
    tmp_path: Path,
) -> None:
    class ExitAfterHealthProcess(FakeProcess):
        def __init__(self) -> None:
            super().__init__()
            self.poll_count = 0

        def poll(self) -> int | None:
            self.poll_count += 1
            return None if self.poll_count == 1 else 9

    process = ExitAfterHealthProcess()
    http_transport = _health_transport([200], [])
    server = LlamaServer(
        _config(tmp_path),
        process_factory=lambda command, **kwargs: process,
        http_transport=http_transport,
        sleep=lambda seconds: None,
    )

    with pytest.raises(LlamaServerStartupError, match="after reporting healthy"):
        server.start()

    assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    server.close()


def test_ready_response_requires_the_child_to_own_the_configured_port(
    tmp_path: Path,
) -> None:
    process = FakeProcess()
    http_transport = _health_transport([200], [])
    ownership_checks: list[tuple[object, str, int]] = []
    config = _config(tmp_path)

    def reject_foreign_port(process: object, host: str, port: int) -> bool:
        ownership_checks.append((process, host, port))
        return False

    server = LlamaServer(
        config,
        process_factory=lambda command, **kwargs: process,
        http_transport=http_transport,
        sleep=lambda seconds: None,
        port_owner_probe=reject_foreign_port,
    )

    with pytest.raises(LlamaServerStartupError, match="does not own"):
        server.start()

    assert ownership_checks == [(process, "127.0.0.1", config.port)]
    assert process.terminated
    assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    server.close()


def test_default_port_owner_probe_matches_the_listening_process() -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]

    class CurrentProcess:
        pid = os.getpid()

    try:
        assert _process_owns_listening_port(CurrentProcess(), "127.0.0.1", port)
        assert not _process_owns_listening_port(CurrentProcess(), "127.0.0.1", port + 1)
    finally:
        listener.close()


def test_failed_shutdown_retains_owned_process_for_a_later_retry(tmp_path: Path) -> None:
    process = FakeProcess(wait_always_times_out=True)
    http_transport = _health_transport([200], [])
    server = LlamaServer(
        _config(tmp_path),
        process_factory=lambda command, **kwargs: process,
        http_transport=http_transport,
        sleep=lambda seconds: None,
    )
    server.start()

    with pytest.raises(LlamaServerError, match="still running"):
        server.stop()

    assert server.is_running
    assert not process.stdin.closed
    process.wait_always_times_out = False
    server.stop()
    assert not server.is_running
    assert process.stdin.closed and process.stdout.closed and process.stderr.closed
    server.close()


def test_close_interrupts_a_blocked_startup_health_response(tmp_path: Path) -> None:
    class BlockingHealthStream(httpx.SyncByteStream):
        def __init__(self) -> None:
            self.started = Event()
            self.release = Event()
            self.closed = False

        def __iter__(self):
            self.started.set()
            self.release.wait(timeout=5)
            if not self.closed:
                yield b'{"status":"ok"}'

        def close(self) -> None:
            self.closed = True
            self.release.set()

    stream = BlockingHealthStream()
    http_transport = httpx.MockTransport(
        lambda request: httpx.Response(200, stream=stream)
    )
    process = FakeProcess()
    server = LlamaServer(
        _config(tmp_path),
        process_factory=lambda command, **kwargs: process,
        http_transport=http_transport,
    )
    errors: list[BaseException] = []

    def start() -> None:
        try:
            server.start()
        except BaseException as error:
            errors.append(error)

    worker = Thread(target=start)
    worker.start()
    assert stream.started.wait(timeout=1)
    server.close()
    worker.join(timeout=1)

    assert not worker.is_alive()
    assert stream.closed
    assert process.terminated
    assert len(errors) == 1
    assert isinstance(errors[0], LlamaServerStartupError)


def test_close_cancel_is_not_cleared_while_start_is_validating_files(
    tmp_path: Path,
) -> None:
    validation_started = Event()
    release_validation = Event()
    health_requests: list[httpx.Request] = []
    http_transport = _health_transport([503], health_requests)
    spawned: list[list[str]] = []

    class ValidationBlockingServer(LlamaServer):
        def _validate_files(self) -> None:
            validation_started.set()
            assert release_validation.wait(timeout=2)
            super()._validate_files()

    server = ValidationBlockingServer(
        _config(tmp_path),
        process_factory=lambda command, **kwargs: spawned.append(command),
        http_transport=http_transport,
    )
    startup_errors: list[BaseException] = []
    close_errors: list[BaseException] = []

    def start() -> None:
        try:
            server.start()
        except BaseException as error:
            startup_errors.append(error)

    def close() -> None:
        try:
            server.close()
        except BaseException as error:
            close_errors.append(error)

    startup_worker = Thread(target=start)
    startup_worker.start()
    assert validation_started.wait(timeout=1)
    close_worker = Thread(target=close)
    close_worker.start()
    assert server._startup_cancel.wait(timeout=1)
    release_validation.set()
    startup_worker.join(timeout=1)
    close_worker.join(timeout=1)

    assert not startup_worker.is_alive() and not close_worker.is_alive()
    assert len(startup_errors) == 1
    assert isinstance(startup_errors[0], LlamaServerStartupError)
    assert "cancelled" in str(startup_errors[0])
    assert close_errors == []
    assert spawned == []
    assert health_requests == []
    assert not server._startup_cancel.is_set()


@pytest.mark.parametrize(
    "overrides",
    [
        {"host": "0.0.0.0"},
        {"port": 0},
        {"gpu_layers": -1},
        {"parallel_slots": 0},
        {"startup_timeout_seconds": float("nan")},
        {"health_timeout_seconds": float("inf")},
    ],
)
def test_config_or_start_rejects_unsafe_options(
    tmp_path: Path,
    overrides: dict[str, object],
) -> None:
    with pytest.raises((TypeError, ValueError)):
        _config(tmp_path, **overrides)


def test_start_requires_gguf_model_extension(tmp_path: Path) -> None:
    model = tmp_path / "model.bin"
    model.write_bytes(b"not a GGUF")
    config = _config(tmp_path, model_path=model)
    http_transport = _health_transport([200], [])
    server = LlamaServer(config, http_transport=http_transport)

    with pytest.raises(LlamaServerConfigurationError, match="GGUF"):
        server.start()

    server.close()
