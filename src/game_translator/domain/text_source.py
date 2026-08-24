from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

MELONDS_MAIN_RAM_MIN_ADDRESS = 0x02000000
MELONDS_MAIN_RAM_MAX_ADDRESS = 0x02FFFFFF
MELONDS_MAX_POINTER_DEPTH = 4
MELONDS_MAX_READ_BYTES = 512
MELONDS_MAX_TERMINATOR_BYTES = 8
MELONDS_MIN_TIMEOUT_MS = 10
MELONDS_MAX_TIMEOUT_MS = 5_000
SUPPORTED_MELONDS_DECODERS = frozenset(
    {
        "ascii-nul",
        "utf8-nul",
        "utf16le-nul",
    }
)

_GAME_IDENTITY_PATTERN = re.compile(r"[A-Z0-9]{4}\Z")


class TextSourceKind(StrEnum):
    SCREEN_OCR = "SCREEN_OCR"
    MELONDS_GDB = "MELONDS_GDB"


class MelonDsCpu(StrEnum):
    ARM9 = "ARM9"
    ARM7 = "ARM7"


def _bounded_integer(
    value: object,
    field_name: str,
    *,
    minimum: int,
    maximum: int,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be an integer.")
    if not minimum <= value <= maximum:
        raise ValueError(f"{field_name} must be between {minimum} and {maximum}.")
    return value


@dataclass(frozen=True, slots=True)
class MelonDsEndpoint:
    arm9_port: int = 3333
    arm7_port: int = 3334
    timeout_ms: int = 150
    expected_game_identity: str | None = None

    def __post_init__(self) -> None:
        arm9_port = _bounded_integer(
            self.arm9_port,
            "arm9_port",
            minimum=1,
            maximum=65_535,
        )
        arm7_port = _bounded_integer(
            self.arm7_port,
            "arm7_port",
            minimum=1,
            maximum=65_535,
        )
        if arm9_port == arm7_port:
            raise ValueError("ARM9 and ARM7 GDB ports must be different.")
        timeout_ms = _bounded_integer(
            self.timeout_ms,
            "timeout_ms",
            minimum=MELONDS_MIN_TIMEOUT_MS,
            maximum=MELONDS_MAX_TIMEOUT_MS,
        )
        identity = self.expected_game_identity
        if identity is not None:
            if not isinstance(identity, str):
                raise TypeError("expected_game_identity must be a string or None.")
            if identity != identity.strip() or not _GAME_IDENTITY_PATTERN.fullmatch(identity):
                raise ValueError(
                    "expected_game_identity must be a four-character NDS game code."
                )
        object.__setattr__(self, "arm9_port", arm9_port)
        object.__setattr__(self, "arm7_port", arm7_port)
        object.__setattr__(self, "timeout_ms", timeout_ms)

    def port_for(self, cpu: MelonDsCpu) -> int:
        if not isinstance(cpu, MelonDsCpu):
            raise TypeError("cpu must be MelonDsCpu.")
        return self.arm9_port if cpu is MelonDsCpu.ARM9 else self.arm7_port


@dataclass(frozen=True, slots=True)
class MelonDsMemoryBinding:
    cpu: MelonDsCpu
    address: int
    pointer_offsets: tuple[int, ...] = ()
    max_bytes: int = MELONDS_MAX_READ_BYTES
    decoder_id: str = "ascii-nul"
    terminator: bytes = b"\x00"

    def __post_init__(self) -> None:
        if not isinstance(self.cpu, MelonDsCpu):
            raise TypeError("cpu must be MelonDsCpu.")
        address = _bounded_integer(
            self.address,
            "address",
            minimum=MELONDS_MAIN_RAM_MIN_ADDRESS,
            maximum=MELONDS_MAIN_RAM_MAX_ADDRESS,
        )
        if not isinstance(self.pointer_offsets, tuple):
            raise TypeError("pointer_offsets must be a tuple of integers.")
        if len(self.pointer_offsets) > MELONDS_MAX_POINTER_DEPTH:
            raise ValueError(
                f"pointer_offsets must contain at most {MELONDS_MAX_POINTER_DEPTH} values."
            )
        for offset in self.pointer_offsets:
            if isinstance(offset, bool) or not isinstance(offset, int):
                raise TypeError("pointer_offsets must contain integers.")
            if not -0x00FFFFFF <= offset <= 0x00FFFFFF:
                raise ValueError("pointer offsets must fit within the DS/DSi main RAM span.")
        max_bytes = _bounded_integer(
            self.max_bytes,
            "max_bytes",
            minimum=1,
            maximum=MELONDS_MAX_READ_BYTES,
        )
        if not self.pointer_offsets and address + max_bytes - 1 > MELONDS_MAIN_RAM_MAX_ADDRESS:
            raise ValueError("the direct read must stay inside DS/DSi main RAM.")
        if not isinstance(self.decoder_id, str):
            raise TypeError("decoder_id must be a string.")
        if self.decoder_id not in SUPPORTED_MELONDS_DECODERS:
            raise ValueError("decoder_id is not a supported built-in decoder.")
        if not isinstance(self.terminator, bytes):
            raise TypeError("terminator must be immutable bytes.")
        if not 1 <= len(self.terminator) <= MELONDS_MAX_TERMINATOR_BYTES:
            raise ValueError(
                f"terminator must contain 1 to {MELONDS_MAX_TERMINATOR_BYTES} bytes."
            )
        expected_terminator = (
            b"\x00\x00" if self.decoder_id == "utf16le-nul" else b"\x00"
        )
        if self.terminator != expected_terminator:
            raise ValueError(
                f"{self.decoder_id} requires terminator "
                f"{expected_terminator.hex()}."
            )
        object.__setattr__(self, "address", address)
        object.__setattr__(self, "max_bytes", max_bytes)


@dataclass(frozen=True, slots=True)
class RegionTextSource:
    kind: TextSourceKind = TextSourceKind.SCREEN_OCR
    melon_ds: MelonDsMemoryBinding | None = None
    fallback_to_ocr: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.kind, TextSourceKind):
            raise TypeError("kind must be TextSourceKind.")
        if not isinstance(self.fallback_to_ocr, bool):
            raise TypeError("fallback_to_ocr must be a boolean.")
        if self.kind is TextSourceKind.SCREEN_OCR:
            if self.melon_ds is not None:
                raise ValueError("SCREEN_OCR must not contain a melonDS binding.")
            if not self.fallback_to_ocr:
                raise ValueError("SCREEN_OCR cannot disable its own OCR source.")
            return
        if not isinstance(self.melon_ds, MelonDsMemoryBinding):
            raise ValueError("MELONDS_GDB requires a melonDS memory binding.")


__all__ = [
    "MELONDS_MAIN_RAM_MAX_ADDRESS",
    "MELONDS_MAIN_RAM_MIN_ADDRESS",
    "MELONDS_MAX_POINTER_DEPTH",
    "MELONDS_MAX_READ_BYTES",
    "MELONDS_MAX_TERMINATOR_BYTES",
    "MELONDS_MAX_TIMEOUT_MS",
    "MELONDS_MIN_TIMEOUT_MS",
    "SUPPORTED_MELONDS_DECODERS",
    "MelonDsCpu",
    "MelonDsEndpoint",
    "MelonDsMemoryBinding",
    "RegionTextSource",
    "TextSourceKind",
]
