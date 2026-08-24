from __future__ import annotations

import socket
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress

from game_translator.application.ports.text_source import (
    TextSourceCancelled,
    TextSourceConnectionError,
    TextSourceProtocolError,
)

GDB_LOOPBACK_HOST = "127.0.0.1"
GDB_MEMORY_CHUNK_BYTES = 256
GDB_MAX_PACKET_BYTES = 4_096
_INITIAL_ACK = b"+"
_INTERRUPT = b"\x03"
_SUPPORTED_QUERY = b"qSupported:QStartNoAckMode+"
_START_NO_ACK_MODE = b"QStartNoAckMode"
_CONTINUE = b"vCont;c"
_DETACH = b"D"


def _packet(payload: bytes) -> bytes:
    checksum = sum(payload) & 0xFF
    return b"$" + payload + b"#" + f"{checksum:02x}".encode("ascii")


class GdbRemoteClient:
    """Small melonDS-specific, read-only GDB remote client."""

    def __init__(self, port: int, timeout_ms: int) -> None:
        if isinstance(port, bool) or not isinstance(port, int):
            raise TypeError("port must be an integer.")
        if not 1 <= port <= 65_535:
            raise ValueError("port must be between 1 and 65535.")
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int):
            raise TypeError("timeout_ms must be an integer.")
        if timeout_ms <= 0:
            raise ValueError("timeout_ms must be positive.")
        self._port = port
        self._timeout_seconds = timeout_ms / 1_000
        self._socket: socket.socket | None = None
        self._received = bytearray()
        self._no_ack = False
        self._stopped = False
        self._closed = False
        self._abort_requested = threading.Event()
        self._abort_lock = threading.Lock()
        self._lock = threading.RLock()

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._socket is not None and not self._closed

    def connect(self) -> None:
        with self._lock:
            self._connect_locked()

    def _connect_locked(self) -> None:
        if self._abort_requested.is_set():
            raise TextSourceConnectionError("melonDS GDB operation was aborted.")
        if self._socket is not None:
            return
        if self._closed:
            raise TextSourceConnectionError("melonDS GDB client is closed.")
        try:
            connection = socket.create_connection(
                (GDB_LOOPBACK_HOST, self._port),
                timeout=self._timeout_seconds,
            )
            connection.settimeout(self._timeout_seconds)
            self._socket = connection
            if self._abort_requested.is_set():
                self._close_socket_only()
                raise TextSourceConnectionError(
                    "melonDS GDB operation was aborted."
                )
            self._sendall(_INITIAL_ACK)
            if self._take_byte() != ord("+"):
                raise TextSourceProtocolError(
                    "melonDS GDB initial handshake was rejected."
                )
            supported = self._exchange(
                _SUPPORTED_QUERY,
                acknowledge_response=True,
            )
            if supported.startswith(b"E"):
                raise TextSourceProtocolError(
                    "melonDS GDB capability negotiation failed."
                )
            no_ack_response = self._exchange(
                _START_NO_ACK_MODE,
                acknowledge_response=False,
            )
            if no_ack_response != b"OK":
                raise TextSourceProtocolError(
                    "melonDS GDB no-ack negotiation failed."
                )
            self._no_ack = True
            self._request_continue_locked()
            self._stopped = False
        except (TextSourceConnectionError, TextSourceProtocolError):
            self._close_socket_only()
            raise
        except (OSError, TimeoutError) as error:
            self._close_socket_only()
            raise TextSourceConnectionError(
                "melonDS GDB connection failed."
            ) from error

    @contextmanager
    def stopped(self) -> Iterator[GdbRemoteClient]:
        self._lock.acquire()
        try:
            self._connect_locked()
            try:
                self._interrupt_locked()
            except Exception:
                self._resume_best_effort_locked()
                raise
            try:
                yield self
            finally:
                self._continue_locked()
        finally:
            self._lock.release()

    def _interrupt_locked(self) -> None:
        if self._stopped:
            return
        self._sendall(_INTERRUPT)
        try:
            response = self._receive_packet(acknowledge=False)
        except Exception:
            # Once Ctrl-C was delivered the target may already be stopped even
            # if its stop reply was malformed or lost.  Mark it for the
            # context-manager's best-effort resume before failing closed.
            self._stopped = True
            raise
        if not response or response[:1] not in (b"S", b"T"):
            self._stopped = True
            raise TextSourceProtocolError(
                "melonDS GDB did not report a stopped CPU."
            )
        self._stopped = True

    def _continue_locked(self) -> None:
        if not self._stopped:
            return
        self._request_continue_locked()
        self._stopped = False

    def _resume_best_effort_locked(self) -> None:
        if self._socket is None or not self._stopped:
            return
        with suppress(Exception):
            self._request_continue_locked()
        self._stopped = False

    def _request_continue_locked(self) -> None:
        response = self._exchange(
            _CONTINUE,
            acknowledge_response=False,
        )
        if response != b"OK":
            raise TextSourceProtocolError(
                "melonDS GDB continue command was rejected."
            )

    def read_memory(
        self,
        address: int,
        length: int,
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> bytes:
        with self._lock:
            if not self._stopped:
                raise TextSourceProtocolError(
                    "melonDS memory reads require a stopped CPU."
                )
            if isinstance(address, bool) or not isinstance(address, int):
                raise TypeError("address must be an integer.")
            if not 0 <= address <= 0xFFFFFFFF:
                raise ValueError("address must be an unsigned 32-bit value.")
            if isinstance(length, bool) or not isinstance(length, int):
                raise TypeError("length must be an integer.")
            if length < 0:
                raise ValueError("length must not be negative.")
            if length == 0:
                return b""
            if address + length - 1 > 0xFFFFFFFF:
                raise ValueError("memory read exceeds the 32-bit address space.")

            chunks: list[bytes] = []
            offset = 0
            while offset < length:
                if is_cancelled is not None:
                    cancelled = is_cancelled()
                    if not isinstance(cancelled, bool):
                        raise TypeError("is_cancelled must return a boolean.")
                    if cancelled:
                        raise TextSourceCancelled("text-source read was cancelled")
                chunk_length = min(GDB_MEMORY_CHUNK_BYTES, length - offset)
                command = (
                    f"m{address + offset:08X},{chunk_length:08X}".encode("ascii")
                )
                response = self._exchange(
                    command,
                    acknowledge_response=False,
                )
                if response.startswith(b"E"):
                    raise TextSourceProtocolError(
                        "melonDS GDB rejected a memory read."
                    )
                expected_hex_length = chunk_length * 2
                if len(response) != expected_hex_length:
                    raise TextSourceProtocolError(
                        "melonDS GDB returned an incomplete memory read."
                    )
                try:
                    chunk = bytes.fromhex(response.decode("ascii"))
                except (UnicodeDecodeError, ValueError) as error:
                    raise TextSourceProtocolError(
                        "melonDS GDB returned invalid memory data."
                    ) from error
                chunks.append(chunk)
                offset += chunk_length
            return b"".join(chunks)

    def _exchange(
        self,
        payload: bytes,
        *,
        acknowledge_response: bool,
    ) -> bytes:
        frame = _packet(payload)
        if self._no_ack:
            self._sendall(frame)
        else:
            for attempt in range(2):
                self._sendall(frame)
                acknowledgement = self._take_byte()
                if acknowledgement == ord("+"):
                    break
                if acknowledgement != ord("-") or attempt == 1:
                    raise TextSourceProtocolError(
                        "melonDS GDB command acknowledgement failed."
                    )
            else:  # pragma: no cover - the loop always breaks or raises
                raise TextSourceProtocolError(
                    "melonDS GDB command acknowledgement failed."
                )
        return self._receive_packet(acknowledge=acknowledge_response)

    def _receive_packet(self, *, acknowledge: bool) -> bytes:
        for checksum_attempt in range(2):
            marker = self._take_byte()
            while marker == ord("+"):
                marker = self._take_byte()
            if marker != ord("$"):
                raise TextSourceProtocolError(
                    "melonDS GDB returned an invalid packet marker."
                )

            payload = bytearray()
            while True:
                value = self._take_byte()
                if value == ord("#"):
                    break
                payload.append(value)
                if len(payload) > GDB_MAX_PACKET_BYTES:
                    raise TextSourceProtocolError(
                        "melonDS GDB packet exceeded the safe size limit."
                    )
            checksum_bytes = bytes((self._take_byte(), self._take_byte()))
            try:
                received_checksum = int(checksum_bytes.decode("ascii"), 16)
            except (UnicodeDecodeError, ValueError) as error:
                raise TextSourceProtocolError(
                    "melonDS GDB packet checksum was invalid."
                ) from error
            expected_checksum = sum(payload) & 0xFF
            if received_checksum == expected_checksum:
                if acknowledge:
                    self._sendall(b"+")
                return bytes(payload)
            if not acknowledge or checksum_attempt == 1:
                raise TextSourceProtocolError(
                    "melonDS GDB packet checksum did not match."
                )
            self._sendall(b"-")
        raise TextSourceProtocolError(
            "melonDS GDB packet checksum did not match."
        )

    def _take_byte(self) -> int:
        if not self._received:
            self._receive_more()
        value = self._received[0]
        del self._received[0]
        return value

    def _receive_more(self) -> None:
        connection = self._socket
        if connection is None:
            raise TextSourceConnectionError("melonDS GDB is not connected.")
        try:
            chunk = connection.recv(GDB_MAX_PACKET_BYTES)
        except (OSError, TimeoutError) as error:
            raise TextSourceConnectionError(
                "melonDS GDB operation timed out or disconnected."
            ) from error
        if not chunk:
            raise TextSourceConnectionError(
                "melonDS GDB closed the connection."
            )
        self._received.extend(chunk)

    def _sendall(self, data: bytes) -> None:
        connection = self._socket
        if connection is None:
            raise TextSourceConnectionError("melonDS GDB is not connected.")
        try:
            connection.sendall(data)
        except (OSError, TimeoutError) as error:
            raise TextSourceConnectionError(
                "melonDS GDB operation timed out or disconnected."
            ) from error

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            connection = self._socket
            if connection is not None:
                self._resume_best_effort_locked()
                with suppress(Exception):
                    response = self._exchange(
                        _DETACH,
                        acknowledge_response=False,
                    )
                    if response != b"OK":
                        raise TextSourceProtocolError(
                            "melonDS GDB detach command was rejected."
                        )
                self._close_socket_only()
            self._closed = True

    def abort(self) -> bool:
        """Best-effort wake an in-flight socket operation from another thread."""

        # Do not acquire ``_lock`` here: the read thread intentionally holds it
        # while blocked in recv().  The separate lock only makes concurrent
        # abort requests idempotent; shutdown() is what wakes the read thread.
        with self._abort_lock:
            first_request = not self._abort_requested.is_set()
            self._abort_requested.set()
            connection = self._socket
        if connection is not None:
            with suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
            with suppress(OSError):
                connection.close()
        return first_request

    def _close_socket_only(self) -> None:
        connection = self._socket
        self._socket = None
        self._received.clear()
        self._stopped = False
        self._no_ack = False
        if connection is None:
            return
        with suppress(OSError):
            connection.shutdown(socket.SHUT_RDWR)
        with suppress(OSError):
            connection.close()


__all__ = [
    "GDB_LOOPBACK_HOST",
    "GDB_MAX_PACKET_BYTES",
    "GDB_MEMORY_CHUNK_BYTES",
    "GdbRemoteClient",
]
