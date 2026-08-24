from __future__ import annotations

import json
import math
import socket
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
from threading import Event, Lock, RLock
from typing import Any, Protocol

import httpx
import psutil

_HEALTH_BODY_LIMIT_BYTES = 4096
_PORT_PROBE_TIMEOUT_SECONDS = 0.1


class LlamaServerError(RuntimeError):
    """Base error for local llama-server lifecycle failures."""


class LlamaServerConfigurationError(LlamaServerError):
    """The executable, GGUF, or explicit server option is invalid."""


class LlamaServerStartupError(LlamaServerError):
    """The owned llama-server process did not become healthy."""


def _positive_int(value: object, field_name: str, *, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be an integer.")
    if value <= 0 or (maximum is not None and value > maximum):
        requirement = (
            f"positive and no greater than {maximum}"
            if maximum is not None
            else "positive"
        )
        raise ValueError(f"{field_name} must be {requirement}.")
    return value


def _positive_float(value: object, field_name: str) -> float:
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


def _check_health_wait(
    *,
    deadline: float,
    monotonic: Callable[[], float],
    cancelled: Callable[[], bool],
) -> float:
    if cancelled():
        raise LlamaServerStartupError("llama-server startup was cancelled.")
    now = monotonic()
    if now >= deadline:
        raise LlamaServerStartupError("llama-server health readiness timed out.")
    return now


def _read_health_status(
    response: httpx.Response,
    *,
    deadline: float,
    monotonic: Callable[[], float],
    cancelled: Callable[[], bool],
) -> str:
    body = bytearray()
    for chunk in response.iter_bytes(chunk_size=1):
        _check_health_wait(
            deadline=deadline,
            monotonic=monotonic,
            cancelled=cancelled,
        )
        body.extend(chunk)
        if len(body) > _HEALTH_BODY_LIMIT_BYTES:
            raise LlamaServerStartupError(
                "llama-server health response exceeded the size limit."
            )
    _check_health_wait(
        deadline=deadline,
        monotonic=monotonic,
        cancelled=cancelled,
    )
    try:
        payload = json.loads(
            body,
            object_pairs_hook=_reject_duplicate_pairs,
            parse_constant=_reject_nonfinite,
        )
    except (json.JSONDecodeError, UnicodeError, ValueError, RecursionError, TypeError):
        raise LlamaServerStartupError(
            "llama-server health returned malformed JSON."
        ) from None
    if not isinstance(payload, dict) or not isinstance(payload.get("status"), str):
        raise LlamaServerStartupError(
            "llama-server health returned an invalid status payload."
        )
    return payload["status"]


def _port_is_listening(host: str, port: int) -> bool:
    try:
        with socket.create_connection(
            (host, port),
            timeout=_PORT_PROBE_TIMEOUT_SECONDS,
        ):
            return True
    except OSError:
        return False


def _process_owns_listening_port(process: object, host: str, port: int) -> bool:
    pid = getattr(process, "pid", None)
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        expected_addresses = {
            ip_address(sockaddr[0].split("%", maxsplit=1)[0])
            for _family, _type, _protocol, _canonical_name, sockaddr in socket.getaddrinfo(
                host,
                port,
                type=socket.SOCK_STREAM,
            )
        }
        connections = psutil.Process(pid).net_connections(kind="tcp")
    except (OSError, TypeError, ValueError, psutil.Error):
        return False
    for connection in connections:
        if connection.status != psutil.CONN_LISTEN or not connection.laddr:
            continue
        address = getattr(connection.laddr, "ip", connection.laddr[0])
        listening_port = getattr(connection.laddr, "port", connection.laddr[1])
        try:
            parsed_address = ip_address(str(address).split("%", maxsplit=1)[0])
        except ValueError:
            continue
        if listening_port == port and parsed_address in expected_addresses:
            return True
    return False


@dataclass(frozen=True, slots=True)
class LlamaServerConfig:
    executable_path: Path
    model_path: Path
    model_alias: str | None = None
    chat_template_path: Path | None = None
    enable_jinja: bool = False
    reasoning_mode: str | None = None
    disable_web_ui: bool = True
    flash_attention: str | None = None
    host: str = "127.0.0.1"
    port: int = 8080
    context_size: int = 4096
    gpu_layers: int = 0
    parallel_slots: int = 1
    batch_size: int = 512
    threads: int | None = None
    startup_timeout_seconds: float = 120.0
    health_timeout_seconds: float = 2.0
    health_poll_interval_seconds: float = 0.1
    shutdown_timeout_seconds: float = 5.0

    def __post_init__(self) -> None:
        if not isinstance(self.executable_path, Path):
            raise TypeError("executable_path must be Path.")
        if not isinstance(self.model_path, Path):
            raise TypeError("model_path must be Path.")
        if self.model_alias is not None and (
            not isinstance(self.model_alias, str)
            or not self.model_alias
            or self.model_alias != self.model_alias.strip()
            or len(self.model_alias) > 256
            or any(ord(character) < 32 for character in self.model_alias)
        ):
            raise ValueError("model_alias must be clean non-empty text or None.")
        if self.chat_template_path is not None and not isinstance(
            self.chat_template_path,
            Path,
        ):
            raise TypeError("chat_template_path must be Path or None.")
        if not isinstance(self.enable_jinja, bool):
            raise TypeError("enable_jinja must be a boolean.")
        if self.chat_template_path is not None and not self.enable_jinja:
            raise ValueError("chat_template_path requires enable_jinja=True.")
        if self.reasoning_mode not in {None, "off", "on", "auto"}:
            raise ValueError("reasoning_mode must be off, on, auto, or None.")
        if not isinstance(self.disable_web_ui, bool):
            raise TypeError("disable_web_ui must be a boolean.")
        if self.flash_attention not in {None, "auto", "on", "off"}:
            raise ValueError("flash_attention must be auto, on, off, or None.")
        if self.host not in {"127.0.0.1", "localhost"}:
            raise ValueError("host must remain on localhost.")
        _positive_int(self.port, "port", maximum=65535)
        _positive_int(self.context_size, "context_size")
        if isinstance(self.gpu_layers, bool) or not isinstance(self.gpu_layers, int):
            raise TypeError("gpu_layers must be an integer.")
        if self.gpu_layers < 0:
            raise ValueError("gpu_layers must be non-negative.")
        _positive_int(self.parallel_slots, "parallel_slots")
        _positive_int(self.batch_size, "batch_size")
        if self.threads is not None:
            _positive_int(self.threads, "threads")
        _positive_float(self.startup_timeout_seconds, "startup_timeout_seconds")
        _positive_float(self.health_timeout_seconds, "health_timeout_seconds")
        _positive_float(self.health_poll_interval_seconds, "health_poll_interval_seconds")
        _positive_float(self.shutdown_timeout_seconds, "shutdown_timeout_seconds")

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def health_url(self) -> str:
        return self.base_url + "/health"

    @property
    def chat_completions_url(self) -> str:
        return self.base_url + "/v1/chat/completions"

    def command(self) -> tuple[str, ...]:
        command = [
            str(self.executable_path),
            "--model",
            str(self.model_path),
        ]
        if self.model_alias is not None:
            command.extend(("--alias", self.model_alias))
        command.extend(
            (
                "--host",
                self.host,
                "--port",
                str(self.port),
                "--ctx-size",
                str(self.context_size),
                "--n-gpu-layers",
                str(self.gpu_layers),
                "--parallel",
                str(self.parallel_slots),
                "--batch-size",
                str(self.batch_size),
            )
        )
        if self.threads is not None:
            command.extend(("--threads", str(self.threads)))
        if self.flash_attention is not None:
            command.extend(("--flash-attn", self.flash_attention))
        if self.enable_jinja:
            command.append("--jinja")
        if self.chat_template_path is not None:
            command.extend(("--chat-template-file", str(self.chat_template_path)))
        if self.reasoning_mode is not None:
            command.extend(("--reasoning", self.reasoning_mode))
        if self.disable_web_ui:
            command.append("--no-webui")
        return tuple(command)


class _ProcessFactory(Protocol):
    def __call__(self, command: list[str], **kwargs: object) -> Any: ...


class _PortOwnerProbe(Protocol):
    def __call__(self, process: object, host: str, port: int) -> bool: ...


def _close_process_handles(process: object) -> None:
    closed: set[int] = set()
    for name in ("stdin", "stdout", "stderr"):
        handle = getattr(process, name, None)
        if handle is None or id(handle) in closed:
            continue
        closed.add(id(handle))
        close = getattr(handle, "close", None)
        if callable(close):
            with suppress(OSError, ValueError):
                close()


class LlamaServer:
    """Own a localhost llama-server process and its bounded health lifecycle."""

    def __init__(
        self,
        config: LlamaServerConfig,
        *,
        process_factory: _ProcessFactory = subprocess.Popen,
        http_transport: httpx.BaseTransport | None = None,
        monotonic: Any = time.monotonic,
        sleep: Any = time.sleep,
        port_owner_probe: _PortOwnerProbe | None = None,
    ) -> None:
        if not isinstance(config, LlamaServerConfig):
            raise TypeError("config must be LlamaServerConfig.")
        if not callable(process_factory):
            raise TypeError("process_factory must be callable.")
        if not callable(monotonic) or not callable(sleep):
            raise TypeError("monotonic and sleep must be callable.")
        if http_transport is not None and not isinstance(
            http_transport, httpx.BaseTransport
        ):
            raise TypeError("http_transport must be an httpx.BaseTransport or None.")
        if port_owner_probe is not None and not callable(port_owner_probe):
            raise TypeError("port_owner_probe must be callable.")
        self.config = config
        self._process_factory = process_factory
        self._port_owner_probe = (
            _process_owns_listening_port if port_owner_probe is None else port_owner_probe
        )
        client_options: dict[str, object] = {"trust_env": False}
        if http_transport is not None:
            client_options["transport"] = http_transport
        self._http_client = httpx.Client(**client_options)
        self._monotonic = monotonic
        self._sleep = sleep
        self._process: Any | None = None
        self._startup_response: httpx.Response | None = None
        self._startup_cancel = Event()
        self._startup_cancel_lock = Lock()
        self._startup_cancel_requests = 0
        self._ready = False
        self._closed = False
        self._lock = RLock()

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._process is not None and self._process.poll() is None

    @property
    def is_ready(self) -> bool:
        with self._lock:
            return self._ready and self._process is not None and self._process.poll() is None

    def start(
        self,
        *,
        is_cancelled: Callable[[], bool] = lambda: False,
    ) -> str:
        if not callable(is_cancelled):
            raise TypeError("is_cancelled must be callable.")
        with self._lock:
            if self._closed:
                raise LlamaServerError("llama-server lifecycle is closed.")
            self._raise_if_startup_cancelled(is_cancelled)
            if self._process is not None:
                if self._process.poll() is None:
                    if self._ready:
                        return self.config.base_url
                    raise LlamaServerError(
                        "llama-server is still owned but is not ready; stop it first."
                    )
                self._discard_exited_process()
            self._validate_files()
            self._raise_if_startup_cancelled(is_cancelled)
            port_is_listening = _port_is_listening(self.config.host, self.config.port)
            self._raise_if_startup_cancelled(is_cancelled)
            if port_is_listening:
                raise LlamaServerStartupError(
                    "llama-server port is already in use."
                )
            try:
                self._process = self._process_factory(
                    list(self.config.command()),
                    shell=False,
                    cwd=str(self.config.executable_path.parent),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except (OSError, subprocess.SubprocessError, ValueError):
                self._process = None
                raise LlamaServerStartupError(
                    "llama-server process could not be started."
                ) from None
            try:
                self._wait_until_healthy(is_cancelled)
                self._raise_if_startup_cancelled(is_cancelled)
            except BaseException:
                self._stop_owned_process()
                raise
            self._ready = True
            return self.config.base_url

    def _validate_files(self) -> None:
        if not self.config.executable_path.is_file():
            raise LlamaServerConfigurationError("llama-server executable is unavailable.")
        if not self.config.model_path.is_file():
            raise LlamaServerConfigurationError("GGUF model is unavailable.")
        if self.config.model_path.suffix.casefold() != ".gguf":
            raise LlamaServerConfigurationError("model_path must reference a GGUF file.")
        if (
            self.config.chat_template_path is not None
            and not self.config.chat_template_path.is_file()
        ):
            raise LlamaServerConfigurationError("chat template is unavailable.")

    def _wait_until_healthy(self, is_cancelled: Callable[[], bool]) -> None:
        process = self._process
        if process is None:  # pragma: no cover - guarded by start()
            raise LlamaServerStartupError("llama-server process was not created.")
        deadline = self._monotonic() + self.config.startup_timeout_seconds
        def cancelled() -> bool:
            return self._startup_cancel.is_set() or is_cancelled()

        while True:
            now = _check_health_wait(
                deadline=deadline,
                monotonic=self._monotonic,
                cancelled=cancelled,
            )
            return_code = process.poll()
            if return_code is not None:
                raise LlamaServerStartupError(
                    f"llama-server exited before health was ready (exit code {return_code})."
                )
            try:
                with self._http_client.stream(
                    "GET",
                    self.config.health_url,
                    timeout=min(
                        self.config.health_timeout_seconds,
                        deadline - now,
                    ),
                ) as response:
                    self._register_startup_response(response)
                    try:
                        status_code = response.status_code
                        health_status = (
                            _read_health_status(
                                response,
                                deadline=deadline,
                                monotonic=self._monotonic,
                                cancelled=cancelled,
                            )
                            if status_code == 200
                            else None
                        )
                    finally:
                        self._clear_startup_response(response)
            except httpx.RequestError:
                if cancelled():
                    raise LlamaServerStartupError(
                        "llama-server startup was cancelled."
                    ) from None
                status_code = 503
            except LlamaServerStartupError:
                self._raise_if_startup_cancelled(is_cancelled)
                raise
            except (httpx.HTTPError, RuntimeError, ValueError):
                self._raise_if_startup_cancelled(is_cancelled)
                raise LlamaServerStartupError("llama-server health request failed.") from None
            if status_code == 200:
                if health_status == "ok":
                    now = _check_health_wait(
                        deadline=deadline,
                        monotonic=self._monotonic,
                        cancelled=cancelled,
                    )
                    self._sleep(
                        min(
                            self.config.health_poll_interval_seconds,
                            deadline - now,
                        )
                    )
                    _check_health_wait(
                        deadline=deadline,
                        monotonic=self._monotonic,
                        cancelled=cancelled,
                    )
                    return_code = process.poll()
                    if return_code is not None:
                        raise LlamaServerStartupError(
                            "llama-server exited after reporting healthy "
                            f"(exit code {return_code})."
                        )
                    try:
                        owns_port = self._port_owner_probe(
                            process,
                            self.config.host,
                            self.config.port,
                        )
                    except Exception:
                        owns_port = False
                    if not owns_port:
                        raise LlamaServerStartupError(
                            "llama-server process does not own the configured port."
                        )
                    _check_health_wait(
                        deadline=deadline,
                        monotonic=self._monotonic,
                        cancelled=cancelled,
                    )
                    return_code = process.poll()
                    if return_code is not None:
                        raise LlamaServerStartupError(
                            "llama-server exited after port ownership verification "
                            f"(exit code {return_code})."
                        )
                    return
                raise LlamaServerStartupError(
                    "llama-server health status was not ready."
                )
            if status_code != 503:
                raise LlamaServerStartupError(
                    f"llama-server health returned HTTP {status_code}."
                )
            now = _check_health_wait(
                deadline=deadline,
                monotonic=self._monotonic,
                cancelled=cancelled,
            )
            self._sleep(min(self.config.health_poll_interval_seconds, deadline - now))

    def stop(self) -> None:
        self._begin_startup_cancel()
        try:
            with self._lock:
                self._stop_owned_process()
        finally:
            self._end_startup_cancel()

    def _raise_if_startup_cancelled(
        self,
        is_cancelled: Callable[[], bool] = lambda: False,
    ) -> None:
        if self._startup_cancel.is_set() or is_cancelled():
            raise LlamaServerStartupError("llama-server startup was cancelled.")

    def _begin_startup_cancel(self) -> None:
        with self._startup_cancel_lock:
            self._startup_cancel_requests += 1
            self._startup_cancel.set()
            response = self._startup_response
        if response is not None:
            with suppress(Exception):
                response.close()

    def _end_startup_cancel(self) -> None:
        with self._startup_cancel_lock:
            self._startup_cancel_requests -= 1
            if self._startup_cancel_requests == 0:
                self._startup_cancel.clear()

    def _register_startup_response(self, response: httpx.Response) -> None:
        with self._startup_cancel_lock:
            self._startup_response = response
            should_close = self._startup_cancel.is_set()
        if should_close:
            with suppress(Exception):
                response.close()

    def _clear_startup_response(self, response: httpx.Response) -> None:
        with self._startup_cancel_lock:
            if self._startup_response is response:
                self._startup_response = None

    def _discard_exited_process(self) -> None:
        process = self._process
        self._process = None
        self._ready = False
        if process is not None:
            _close_process_handles(process)

    def _stop_owned_process(self) -> None:
        process = self._process
        self._ready = False
        if process is None:
            return
        error: Exception | None = None
        try:
            if process.poll() is None:
                try:
                    process.terminate()
                except (OSError, subprocess.SubprocessError) as caught:
                    error = caught
                try:
                    process.wait(timeout=self.config.shutdown_timeout_seconds)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                        process.wait(timeout=self.config.shutdown_timeout_seconds)
                    except (OSError, subprocess.SubprocessError) as caught:
                        error = caught
                except (OSError, subprocess.SubprocessError) as caught:
                    error = caught
        except (OSError, subprocess.SubprocessError) as caught:
            error = caught
        try:
            still_running = process.poll() is None
        except (OSError, subprocess.SubprocessError) as caught:
            error = caught
            still_running = True
        if still_running:
            raise LlamaServerError(
                "llama-server process is still running after shutdown attempts."
            ) from None
        self._process = None
        try:
            _close_process_handles(process)
        finally:
            with self._startup_cancel_lock:
                self._startup_response = None
        if error is not None:
            raise LlamaServerError("llama-server process could not be stopped cleanly.") from None

    def close(self) -> None:
        self._begin_startup_cancel()
        try:
            with self._lock:
                if self._closed:
                    return
                self._stop_owned_process()
                self._http_client.close()
                self._closed = True
        finally:
            self._end_startup_cancel()

    def __enter__(self) -> LlamaServer:
        try:
            self.start()
        except BaseException as startup_error:
            try:
                self.close()
            except BaseException as cleanup_error:
                raise cleanup_error from startup_error
            raise
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        del exc_type, exc_value, traceback
        self.close()


__all__ = [
    "LlamaServer",
    "LlamaServerConfig",
    "LlamaServerConfigurationError",
    "LlamaServerError",
    "LlamaServerStartupError",
]
