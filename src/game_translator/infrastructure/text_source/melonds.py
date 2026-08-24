from __future__ import annotations

import threading
import unicodedata
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from time import perf_counter_ns

from game_translator.application.ports.text_source import (
    TextSourceBoundsError,
    TextSourceCancelled,
    TextSourceConnectionError,
    TextSourceDecodeError,
    TextSourceIdentityError,
    TextSourceProtocolError,
    TextSourceReadResult,
)
from game_translator.domain.text_source import (
    MELONDS_MAIN_RAM_MAX_ADDRESS,
    MELONDS_MAIN_RAM_MIN_ADDRESS,
    MelonDsEndpoint,
    MelonDsMemoryBinding,
)
from game_translator.infrastructure.text_source.gdb_remote import GdbRemoteClient

MELONDS_GAME_CODE_ADDRESS = 0x027FFE0C
MELONDS_GAME_CODE_BYTES = 4
_ALLOWED_CONTROL_CHARACTERS = frozenset({"\t", "\n", "\r"})

ClientKey = int
ClientFactory = Callable[[int, int], GdbRemoteClient]


@dataclass(frozen=True, slots=True)
class _CachedClient:
    client: GdbRemoteClient
    timeout_ms: int


def _checked_cancelled(is_cancelled: Callable[[], bool]) -> bool:
    value = is_cancelled()
    if not isinstance(value, bool):
        raise TypeError("is_cancelled must return a boolean.")
    return value


def _ensure_guest_range(address: int, length: int) -> None:
    if isinstance(address, bool) or not isinstance(address, int):
        raise TextSourceBoundsError("guest-memory address is invalid")
    if isinstance(length, bool) or not isinstance(length, int) or length <= 0:
        raise TextSourceBoundsError("guest-memory length is invalid")
    if not MELONDS_MAIN_RAM_MIN_ADDRESS <= address <= MELONDS_MAIN_RAM_MAX_ADDRESS:
        raise TextSourceBoundsError("guest-memory address is outside main RAM")
    if address + length - 1 > MELONDS_MAIN_RAM_MAX_ADDRESS:
        raise TextSourceBoundsError("guest-memory read exceeds main RAM")


def _terminator_offset(
    raw: bytes,
    terminator: bytes,
    *,
    alignment: int,
) -> int:
    for offset in range(0, len(raw) - len(terminator) + 1, alignment):
        if raw[offset : offset + len(terminator)] == terminator:
            return offset
    raise TextSourceDecodeError("configured text terminator was not found")


def decode_melon_ds_text(raw: bytes, binding: MelonDsMemoryBinding) -> str:
    if not isinstance(raw, bytes):
        raise TypeError("raw must be immutable bytes.")
    if not isinstance(binding, MelonDsMemoryBinding):
        raise TypeError("binding must be MelonDsMemoryBinding.")
    if len(raw) != binding.max_bytes:
        raise TextSourceDecodeError("guest-memory text read was incomplete")

    if binding.decoder_id == "ascii-nul":
        if binding.terminator != b"\x00":
            raise TextSourceDecodeError("ascii-nul requires a NUL terminator")
        offset = _terminator_offset(raw, binding.terminator, alignment=1)
        codec = "ascii"
    elif binding.decoder_id == "utf8-nul":
        if binding.terminator != b"\x00":
            raise TextSourceDecodeError("utf8-nul requires a NUL terminator")
        offset = _terminator_offset(raw, binding.terminator, alignment=1)
        codec = "utf-8"
    elif binding.decoder_id == "utf16le-nul":
        if binding.terminator != b"\x00\x00":
            raise TextSourceDecodeError(
                "utf16le-nul requires a two-byte NUL terminator"
            )
        offset = _terminator_offset(raw, binding.terminator, alignment=2)
        if offset % 2:
            raise TextSourceDecodeError("UTF-16 text ended at an invalid boundary")
        codec = "utf-16-le"
    else:
        raise TextSourceDecodeError("configured decoder is not supported")

    payload = raw[:offset]
    try:
        decoded = payload.decode(codec, errors="strict")
    except UnicodeDecodeError as error:
        raise TextSourceDecodeError(
            "guest-memory text did not match the configured decoder"
        ) from error
    if any(
        unicodedata.category(character).startswith("C")
        and character not in _ALLOWED_CONTROL_CHARACTERS
        for character in decoded
    ):
        raise TextSourceDecodeError("decoded text contains unsupported controls")
    return decoded.strip()


class MelonDsTextSourceProvider:
    """Persistent per-endpoint melonDS GDB reader with strict decoding."""

    def __init__(
        self,
        *,
        client_factory: ClientFactory = GdbRemoteClient,
        perf_counter_ns: Callable[[], int] = perf_counter_ns,
    ) -> None:
        if not callable(client_factory):
            raise TypeError("client_factory must be callable.")
        if not callable(perf_counter_ns):
            raise TypeError("perf_counter_ns must be callable.")
        self._client_factory = client_factory
        self._perf_counter_ns = perf_counter_ns
        self._clients: dict[ClientKey, _CachedClient] = {}
        self._active_clients: dict[GdbRemoteClient, int] = {}
        self._clients_lock = threading.RLock()
        self._closed = False

    def read(
        self,
        endpoint: MelonDsEndpoint,
        binding: MelonDsMemoryBinding,
        *,
        is_cancelled: Callable[[], bool],
    ) -> TextSourceReadResult:
        if not isinstance(endpoint, MelonDsEndpoint):
            raise TypeError("endpoint must be MelonDsEndpoint.")
        if not isinstance(binding, MelonDsMemoryBinding):
            raise TypeError("binding must be MelonDsMemoryBinding.")
        if not callable(is_cancelled):
            raise TypeError("is_cancelled must be callable.")
        if _checked_cancelled(is_cancelled):
            raise TextSourceCancelled("text-source read was cancelled")
        if endpoint.expected_game_identity is None:
            raise TextSourceIdentityError(
                "melonDS direct text requires an expected NDS game code"
            )

        started_ns = self._perf_counter_ns()
        port = endpoint.port_for(binding.cpu)
        key = port
        client = self._get_active_client(key, port, endpoint.timeout_ms)
        try:
            try:
                with client.stopped():
                    if _checked_cancelled(is_cancelled):
                        raise TextSourceCancelled("text-source read was cancelled")
                    self._verify_game_identity(client, endpoint, is_cancelled)
                    resolved_address = self._resolve_address(
                        client,
                        binding,
                        is_cancelled,
                    )
                    raw = client.read_memory(
                        resolved_address,
                        binding.max_bytes,
                        is_cancelled=is_cancelled,
                    )
            except (TextSourceConnectionError, TextSourceProtocolError):
                self._discard_client(key, client)
                raise
            if _checked_cancelled(is_cancelled):
                raise TextSourceCancelled("text-source read was cancelled")
            text = decode_melon_ds_text(raw, binding)
            return TextSourceReadResult(
                text=text,
                read_ms=(self._perf_counter_ns() - started_ns) / 1_000_000,
            )
        finally:
            self._release_active_client(client)

    def _get_active_client(
        self,
        key: ClientKey,
        port: int,
        timeout_ms: int,
    ) -> GdbRemoteClient:
        with self._clients_lock:
            if self._closed:
                raise TextSourceConnectionError(
                    "melonDS text-source provider is closed."
                )
            cached = self._clients.get(key)
            if cached is not None and cached.timeout_ms != timeout_ms:
                if self._active_clients.get(cached.client, 0):
                    raise TextSourceConnectionError(
                        "melonDS endpoint settings changed during an active read."
                    )
                self._clients.pop(key, None)
                abort = getattr(cached.client, "abort", None)
                if callable(abort):
                    with suppress(Exception):
                        abort()
                with suppress(Exception):
                    cached.client.close()
                cached = None
            if cached is None:
                client = self._client_factory(port, timeout_ms)
                self._clients[key] = _CachedClient(client, timeout_ms)
            else:
                client = cached.client
            self._active_clients[client] = self._active_clients.get(client, 0) + 1
            return client

    def _release_active_client(self, client: GdbRemoteClient) -> None:
        with self._clients_lock:
            count = self._active_clients.get(client)
            if count is None:
                return
            if count <= 1:
                self._active_clients.pop(client, None)
            else:
                self._active_clients[client] = count - 1

    def _discard_client(
        self,
        key: ClientKey,
        client: GdbRemoteClient,
    ) -> None:
        with self._clients_lock:
            cached = self._clients.get(key)
            if cached is not None and cached.client is client:
                self._clients.pop(key, None)
        client.close()

    def cancel_active(self) -> bool:
        """Wake all currently active GDB reads without touching idle clients."""

        with self._clients_lock:
            clients = tuple(self._active_clients)
            active = frozenset(clients)
            self._clients = {
                key: cached
                for key, cached in self._clients.items()
                if cached.client not in active
            }
        for client in clients:
            client.abort()
        return bool(clients)

    @staticmethod
    def _verify_game_identity(
        client: GdbRemoteClient,
        endpoint: MelonDsEndpoint,
        is_cancelled: Callable[[], bool],
    ) -> None:
        expected = endpoint.expected_game_identity
        if expected is None:
            raise TextSourceIdentityError(
                "melonDS direct text requires an expected NDS game code"
            )
        _ensure_guest_range(MELONDS_GAME_CODE_ADDRESS, MELONDS_GAME_CODE_BYTES)
        observed = client.read_memory(
            MELONDS_GAME_CODE_ADDRESS,
            MELONDS_GAME_CODE_BYTES,
            is_cancelled=is_cancelled,
        )
        try:
            game_code = observed.decode("ascii", errors="strict")
        except UnicodeDecodeError as error:
            raise TextSourceIdentityError(
                "melonDS game identity was not valid ASCII"
            ) from error
        if game_code != expected:
            raise TextSourceIdentityError(
                "running melonDS game does not match the configured profile"
            )

    @staticmethod
    def _resolve_address(
        client: GdbRemoteClient,
        binding: MelonDsMemoryBinding,
        is_cancelled: Callable[[], bool],
    ) -> int:
        current = binding.address
        for offset in binding.pointer_offsets:
            if _checked_cancelled(is_cancelled):
                raise TextSourceCancelled("text-source read was cancelled")
            _ensure_guest_range(current, 4)
            pointer_bytes = client.read_memory(
                current,
                4,
                is_cancelled=is_cancelled,
            )
            pointer = int.from_bytes(pointer_bytes, "little", signed=False)
            current = pointer + offset
            _ensure_guest_range(current, 1)
        _ensure_guest_range(current, binding.max_bytes)
        return current

    def close(self) -> None:
        with self._clients_lock:
            if self._closed:
                return
            self._closed = True
            active_clients = tuple(self._active_clients)
            clients = tuple(
                dict.fromkeys(
                    (
                        *(cached.client for cached in self._clients.values()),
                        *active_clients,
                    )
                )
            )
            self._clients.clear()
            self._active_clients.clear()
        for client in active_clients:
            client.abort()
        for client in clients:
            client.close()


__all__ = [
    "MELONDS_GAME_CODE_ADDRESS",
    "MELONDS_GAME_CODE_BYTES",
    "MelonDsTextSourceProvider",
    "decode_melon_ds_text",
]
