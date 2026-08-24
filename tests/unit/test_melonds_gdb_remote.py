from __future__ import annotations

import queue
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from game_translator.application.ports.text_source import (
    TextSourceConnectionError,
    TextSourceProtocolError,
)
from game_translator.infrastructure.text_source.gdb_remote import (
    GDB_LOOPBACK_HOST,
    GDB_MEMORY_CHUNK_BYTES,
    GdbRemoteClient,
)


def _frame(payload: bytes, *, checksum_delta: int = 0) -> bytes:
    checksum = (sum(payload) + checksum_delta) & 0xFF
    return b"$" + payload + b"#" + f"{checksum:02x}".encode("ascii")


def _recv_exact(connection: socket.socket, length: int) -> bytes:
    result = bytearray()
    while len(result) < length:
        chunk = connection.recv(length - len(result))
        if not chunk:
            raise ConnectionError("client disconnected")
        result.extend(chunk)
    return bytes(result)


def _recv_packet(connection: socket.socket) -> bytes:
    while _recv_exact(connection, 1) != b"$":
        pass
    payload = bytearray()
    while True:
        value = _recv_exact(connection, 1)
        if value == b"#":
            break
        payload.extend(value)
    checksum = int(_recv_exact(connection, 2), 16)
    assert checksum == sum(payload) & 0xFF
    return bytes(payload)


def _send_fragmented(connection: socket.socket, data: bytes) -> None:
    for offset in range(0, len(data), 7):
        connection.sendall(data[offset : offset + 7])


class _FakeGdbServer:
    def __init__(self, mode: str = "ok") -> None:
        self.mode = mode
        self.commands: list[bytes] = []
        self.interrupts = 0
        self.memory_request_received = threading.Event()
        self.errors: queue.Queue[BaseException] = queue.Queue()
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind((GDB_LOOPBACK_HOST, 0))
        self._listener.listen(1)
        self.port = self._listener.getsockname()[1]
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            connection, _address = self._listener.accept()
            with connection:
                connection.settimeout(1)
                assert _recv_exact(connection, 1) == b"+"
                connection.sendall(b"+")

                query = _recv_packet(connection)
                self.commands.append(query)
                connection.sendall(b"+")
                if self.mode == "timeout":
                    time.sleep(0.08)
                    return
                _send_fragmented(
                    connection,
                    _frame(b"PacketSize=480;QStartNoAckMode+;vContSupported+"),
                )
                assert _recv_exact(connection, 1) == b"+"

                no_ack = _recv_packet(connection)
                self.commands.append(no_ack)
                connection.sendall(b"+")
                _send_fragmented(connection, _frame(b"OK"))

                first_continue = _recv_packet(connection)
                self.commands.append(first_continue)
                assert first_continue == b"vCont;c"
                _send_fragmented(connection, _frame(b"OK"))

                assert _recv_exact(connection, 1) == b"\x03"
                self.interrupts += 1
                checksum_delta = 1 if self.mode == "bad-checksum" else 0
                _send_fragmented(
                    connection,
                    _frame(b"T05thread:1;", checksum_delta=checksum_delta),
                )
                if self.mode == "bad-checksum":
                    resumed = _recv_packet(connection)
                    self.commands.append(resumed)
                    assert resumed == b"vCont;c"
                    _send_fragmented(connection, _frame(b"OK"))
                    detach = _recv_packet(connection)
                    self.commands.append(detach)
                    assert detach == b"D"
                    _send_fragmented(connection, _frame(b"OK"))
                    return

                memory = bytes(index & 0xFF for index in range(300))
                served = 0
                while served < len(memory):
                    command = _recv_packet(connection)
                    self.commands.append(command)
                    assert command.startswith(b"m")
                    address_text, length_text = command[1:].split(b",", 1)
                    address = int(address_text, 16)
                    length = int(length_text, 16)
                    assert address == 0x02000000 + served
                    if self.mode == "blocked-memory":
                        self.memory_request_received.set()
                        try:
                            while connection.recv(1):
                                pass
                        except OSError:
                            pass
                        return
                    _send_fragmented(
                        connection,
                        _frame(memory[served : served + length].hex().encode("ascii")),
                    )
                    served += length

                resumed = _recv_packet(connection)
                self.commands.append(resumed)
                assert resumed == b"vCont;c"
                _send_fragmented(connection, _frame(b"OK"))
                detach = _recv_packet(connection)
                self.commands.append(detach)
                assert detach == b"D"
                _send_fragmented(connection, _frame(b"OK"))
        except BaseException as error:
            self.errors.put(error)
        finally:
            self._listener.close()

    def finish(self) -> None:
        self._thread.join(timeout=2)
        assert not self._thread.is_alive()
        if not self.errors.empty():
            raise self.errors.get()

    @contextmanager
    def running(self) -> Iterator[_FakeGdbServer]:
        try:
            yield self
        finally:
            self.finish()


def test_loopback_client_negotiates_reads_fragmented_chunks_and_detaches() -> None:
    with _FakeGdbServer().running() as server:
        client = GdbRemoteClient(server.port, timeout_ms=250)
        client.connect()
        with client.stopped():
            memory = client.read_memory(0x02000000, 300)
        client.close()
        client.close()

    assert memory == bytes(index & 0xFF for index in range(300))
    assert server.interrupts == 1
    assert server.commands[:3] == [
        b"qSupported:QStartNoAckMode+",
        b"QStartNoAckMode",
        b"vCont;c",
    ]
    memory_commands = [item for item in server.commands if item.startswith(b"m")]
    assert [int(item.split(b",", 1)[1], 16) for item in memory_commands] == [
        GDB_MEMORY_CHUNK_BYTES,
        44,
    ]
    assert server.commands[-2:] == [b"vCont;c", b"D"]
    assert all(
        not command.startswith((b"M", b"X", b"P", b"Z", b"k", b"r", b"R"))
        for command in server.commands
    )


def test_no_ack_checksum_failure_is_fail_closed_and_resume_is_best_effort() -> None:
    with _FakeGdbServer("bad-checksum").running() as server:
        client = GdbRemoteClient(server.port, timeout_ms=250)
        client.connect()
        with pytest.raises(
            TextSourceProtocolError,
            match="checksum",
        ), client.stopped():
            raise AssertionError("invalid stop packet must not yield")
        client.close()

    assert server.commands[-2:] == [b"vCont;c", b"D"]


def test_continue_ok_is_consumed_before_the_next_stop_reply() -> None:
    """melonDS replies OK to vCont;c instead of deferring until the stop."""

    with _FakeGdbServer().running() as server:
        client = GdbRemoteClient(server.port, timeout_ms=250)
        client.connect()
        with client.stopped():
            memory = client.read_memory(0x02000000, 300)
        client.close()

    assert memory[:4] == b"\x00\x01\x02\x03"
    assert server.interrupts == 1


def test_abort_wakes_a_blocking_recv_and_close_remains_idempotent() -> None:
    errors: queue.Queue[BaseException] = queue.Queue()

    with _FakeGdbServer("blocked-memory").running() as server:
        client = GdbRemoteClient(server.port, timeout_ms=2_000)
        client.connect()

        def read_blocked_memory() -> None:
            try:
                with client.stopped():
                    client.read_memory(0x02000000, 300)
            except BaseException as error:
                errors.put(error)

        reader = threading.Thread(target=read_blocked_memory, daemon=True)
        reader.start()
        assert server.memory_request_received.wait(timeout=1)
        assert client.abort() is True
        assert client.abort() is False
        reader.join(timeout=1)
        assert not reader.is_alive()
        client.close()
        client.close()

    error = errors.get_nowait()
    assert isinstance(error, TextSourceConnectionError)
    assert str(error) in {
        "melonDS GDB operation timed out or disconnected.",
        "melonDS GDB closed the connection.",
    }
    assert "$" not in str(error)


def test_capability_response_timeout_is_sanitized() -> None:
    with _FakeGdbServer("timeout").running() as server:
        client = GdbRemoteClient(server.port, timeout_ms=30)
        with pytest.raises(TextSourceConnectionError, match="timed out"):
            client.connect()
        client.close()
