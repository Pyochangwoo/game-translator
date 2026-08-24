from __future__ import annotations

import queue
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest

from game_translator.application.ports.text_source import (
    TextSourceBoundsError,
    TextSourceConnectionError,
    TextSourceDecodeError,
    TextSourceIdentityError,
)
from game_translator.domain.text_source import (
    MelonDsCpu,
    MelonDsEndpoint,
    MelonDsMemoryBinding,
)
from game_translator.infrastructure.text_source.melonds import (
    MELONDS_GAME_CODE_ADDRESS,
    MelonDsTextSourceProvider,
    decode_melon_ds_text,
)


class _Client:
    def __init__(self, memory: dict[tuple[int, int], bytes]) -> None:
        self.memory = memory
        self.reads: list[tuple[int, int]] = []
        self.stop_count = 0
        self.abort_count = 0
        self.close_count = 0

    @contextmanager
    def stopped(self) -> Iterator[_Client]:
        self.stop_count += 1
        yield self

    def read_memory(
        self,
        address: int,
        length: int,
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> bytes:
        if is_cancelled is not None and is_cancelled():
            raise AssertionError("unexpected cancellation")
        self.reads.append((address, length))
        return self.memory[(address, length)]

    def close(self) -> None:
        self.close_count += 1

    def abort(self) -> bool:
        self.abort_count += 1
        return self.abort_count == 1


class _BlockingClient:
    def __init__(self) -> None:
        self.read_started = threading.Event()
        self.abort_requested = threading.Event()
        self.abort_count = 0
        self.close_count = 0

    @contextmanager
    def stopped(self) -> Iterator[_BlockingClient]:
        yield self

    def read_memory(
        self,
        address: int,
        length: int,
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> bytes:
        del address, length, is_cancelled
        self.read_started.set()
        if not self.abort_requested.wait(timeout=2):
            raise AssertionError("cancel_active did not wake the fake read")
        raise TextSourceConnectionError("sanitized aborted GDB read")

    def abort(self) -> bool:
        self.abort_count += 1
        self.abort_requested.set()
        return self.abort_count == 1

    def close(self) -> None:
        self.close_count += 1


def _binding(**overrides: object) -> MelonDsMemoryBinding:
    values: dict[str, object] = {
        "cpu": MelonDsCpu.ARM9,
        "address": 0x02000100,
        "max_bytes": 32,
    }
    values.update(overrides)
    return MelonDsMemoryBinding(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("decoder_id", "terminator", "encoded", "expected"),
    [
        ("ascii-nul", b"\x00", b"Mara waits.\x00", "Mara waits."),
        ("utf8-nul", b"\x00", "Pokémon\x00".encode(), "Pokémon"),
        (
            "utf16le-nul",
            b"\x00\x00",
            "Hello".encode("utf-16-le") + b"\x00\x00",
            "Hello",
        ),
    ],
)
def test_strict_decoder_allowlist_decodes_terminated_text(
    decoder_id: str,
    terminator: bytes,
    encoded: bytes,
    expected: str,
) -> None:
    binding = _binding(
        decoder_id=decoder_id,
        terminator=terminator,
        max_bytes=len(encoded) + 4,
    )
    raw = encoded + (b"\xCC" * 4)

    assert decode_melon_ds_text(raw, binding) == expected


def test_decoder_rejects_missing_terminator_and_invalid_utf8() -> None:
    binding = _binding(max_bytes=4, decoder_id="utf8-nul")

    with pytest.raises(TextSourceDecodeError, match="terminator"):
        decode_melon_ds_text(b"text", binding)

    with pytest.raises(TextSourceDecodeError, match="decoder"):
        decode_melon_ds_text(b"\xFF\x00\xCC\xCC", binding)


def test_provider_checks_identity_resolves_pointer_and_reuses_client() -> None:
    root = 0x02000100
    pointer = 0x02000200
    target = pointer + 0x20
    text = b"Engine text\x00" + (b"\xCC" * 20)
    memory = {
        (MELONDS_GAME_CODE_ADDRESS, 4): b"ABCD",
        (root, 4): pointer.to_bytes(4, "little"),
        (target, 32): text,
    }
    client = _Client(memory)
    factory_calls: list[tuple[int, int]] = []

    def factory(port: int, timeout_ms: int) -> _Client:
        factory_calls.append((port, timeout_ms))
        return client

    provider = MelonDsTextSourceProvider(client_factory=factory)  # type: ignore[arg-type]
    endpoint = MelonDsEndpoint(expected_game_identity="ABCD")
    binding = _binding(pointer_offsets=(0x20,))

    first = provider.read(endpoint, binding, is_cancelled=lambda: False)
    second = provider.read(endpoint, binding, is_cancelled=lambda: False)

    assert first.text == second.text == "Engine text"
    assert factory_calls == [(3333, 150)]
    assert client.stop_count == 2
    assert client.reads[:3] == [
        (MELONDS_GAME_CODE_ADDRESS, 4),
        (root, 4),
        (target, 32),
    ]
    provider.close()
    provider.close()
    assert client.close_count == 1


def test_timeout_change_closes_idle_client_before_using_a_replacement() -> None:
    first_text = b"First endpoint\x00" + (b"\xCC" * 17)
    second_text = b"Updated timeout\x00" + (b"\xCC" * 16)
    first_client = _Client(
        {
            (MELONDS_GAME_CODE_ADDRESS, 4): b"ABCD",
            (0x02000100, 32): first_text,
        }
    )
    replacement = _Client(
        {
            (MELONDS_GAME_CODE_ADDRESS, 4): b"ABCD",
            (0x02000100, 32): second_text,
        }
    )
    clients = [first_client, replacement]
    factory_calls: list[tuple[int, int]] = []

    def factory(port: int, timeout_ms: int) -> _Client:
        factory_calls.append((port, timeout_ms))
        return clients.pop(0)

    provider = MelonDsTextSourceProvider(client_factory=factory)  # type: ignore[arg-type]
    initial = MelonDsEndpoint(timeout_ms=150, expected_game_identity="ABCD")
    updated = MelonDsEndpoint(timeout_ms=275, expected_game_identity="ABCD")

    first = provider.read(initial, _binding(), is_cancelled=lambda: False)
    second = provider.read(updated, _binding(), is_cancelled=lambda: False)

    assert first.text == "First endpoint"
    assert second.text == "Updated timeout"
    assert factory_calls == [(3333, 150), (3333, 275)]
    assert first_client.abort_count == first_client.close_count == 1
    assert replacement.close_count == 0
    provider.close()
    assert first_client.close_count == replacement.close_count == 1


def test_provider_fails_closed_on_game_identity_mismatch() -> None:
    client = _Client({(MELONDS_GAME_CODE_ADDRESS, 4): b"WXYZ"})
    provider = MelonDsTextSourceProvider(
        client_factory=lambda _port, _timeout: client  # type: ignore[arg-type]
    )

    with pytest.raises(TextSourceIdentityError, match="does not match"):
        provider.read(
            MelonDsEndpoint(expected_game_identity="ABCD"),
            _binding(),
            is_cancelled=lambda: False,
        )

    assert client.reads == [(MELONDS_GAME_CODE_ADDRESS, 4)]


def test_provider_rejects_missing_game_identity_before_connecting() -> None:
    factory_calls = 0

    def factory(_port: int, _timeout_ms: int) -> _Client:
        nonlocal factory_calls
        factory_calls += 1
        return _Client({})

    provider = MelonDsTextSourceProvider(client_factory=factory)  # type: ignore[arg-type]

    with pytest.raises(TextSourceIdentityError, match="requires"):
        provider.read(
            MelonDsEndpoint(),
            _binding(),
            is_cancelled=lambda: False,
        )

    assert factory_calls == 0


def test_pointer_chain_checks_range_before_final_text_read() -> None:
    root = 0x02000100
    client = _Client(
        {
            (MELONDS_GAME_CODE_ADDRESS, 4): b"ABCD",
            (root, 4): (0x01000000).to_bytes(4, "little"),
        }
    )
    provider = MelonDsTextSourceProvider(
        client_factory=lambda _port, _timeout: client  # type: ignore[arg-type]
    )

    with pytest.raises(TextSourceBoundsError, match="outside"):
        provider.read(
            MelonDsEndpoint(expected_game_identity="ABCD"),
            _binding(pointer_offsets=(0,)),
            is_cancelled=lambda: False,
        )

    assert client.reads == [(MELONDS_GAME_CODE_ADDRESS, 4), (root, 4)]


def test_cancel_active_aborts_discards_and_reconnects_on_the_next_read() -> None:
    blocked = _BlockingClient()
    text = b"Fresh client text\x00" + (b"\xCC" * 14)
    replacement = _Client(
        {
            (MELONDS_GAME_CODE_ADDRESS, 4): b"ABCD",
            (0x02000100, 32): text,
        }
    )
    clients = [blocked, replacement]
    factory_calls: list[tuple[int, int]] = []

    def factory(port: int, timeout_ms: int) -> object:
        factory_calls.append((port, timeout_ms))
        return clients.pop(0)

    provider = MelonDsTextSourceProvider(client_factory=factory)  # type: ignore[arg-type]
    endpoint = MelonDsEndpoint(expected_game_identity="ABCD")
    errors: queue.Queue[BaseException] = queue.Queue()

    def read_until_cancelled() -> None:
        try:
            provider.read(endpoint, _binding(), is_cancelled=lambda: False)
        except BaseException as error:
            errors.put(error)

    reader = threading.Thread(target=read_until_cancelled, daemon=True)
    reader.start()
    assert blocked.read_started.wait(timeout=1)
    with pytest.raises(TextSourceConnectionError, match="settings changed"):
        provider.read(
            MelonDsEndpoint(
                timeout_ms=275,
                expected_game_identity="ABCD",
            ),
            _binding(),
            is_cancelled=lambda: False,
        )
    assert blocked.abort_count == blocked.close_count == 0
    assert provider.cancel_active() is True
    reader.join(timeout=1)
    assert not reader.is_alive()
    assert provider.cancel_active() is False

    error = errors.get_nowait()
    assert isinstance(error, TextSourceConnectionError)
    assert str(error) == "sanitized aborted GDB read"
    assert blocked.abort_count == blocked.close_count == 1

    result = provider.read(endpoint, _binding(), is_cancelled=lambda: False)

    assert result.text == "Fresh client text"
    assert factory_calls == [(3333, 150), (3333, 150)]
    provider.close()
    provider.close()
    assert replacement.close_count == 1
