from __future__ import annotations

import pytest

from game_translator.domain import (
    MELONDS_MAIN_RAM_MAX_ADDRESS,
    MELONDS_MAIN_RAM_MIN_ADDRESS,
    MelonDsCpu,
    MelonDsEndpoint,
    MelonDsMemoryBinding,
    RegionTextSource,
    TextSourceKind,
)


def test_melonds_endpoint_uses_distinct_cpu_ports_and_validated_game_code() -> None:
    endpoint = MelonDsEndpoint(
        arm9_port=4_444,
        arm7_port=4_445,
        timeout_ms=175,
        expected_game_identity="AB12",
    )

    assert endpoint.port_for(MelonDsCpu.ARM9) == 4_444
    assert endpoint.port_for(MelonDsCpu.ARM7) == 4_445


@pytest.mark.parametrize(
    ("overrides", "error", "message"),
    [
        ({"arm9_port": True}, TypeError, "arm9_port must be an integer"),
        ({"arm7_port": 3_333}, ValueError, "ports must be different"),
        ({"timeout_ms": 9}, ValueError, "timeout_ms must be between"),
        (
            {"expected_game_identity": "abc1"},
            ValueError,
            "four-character NDS game code",
        ),
        (
            {"expected_game_identity": "../x"},
            ValueError,
            "four-character NDS game code",
        ),
    ],
)
def test_melonds_endpoint_rejects_unsafe_or_ambiguous_values(
    overrides: dict[str, object],
    error: type[Exception],
    message: str,
) -> None:
    values: dict[str, object] = {
        "arm9_port": 3_333,
        "arm7_port": 3_334,
        "timeout_ms": 150,
    }
    values.update(overrides)

    with pytest.raises(error, match=message):
        MelonDsEndpoint(**values)  # type: ignore[arg-type]


def test_melonds_memory_binding_is_bounded_to_main_ram_and_builtin_decoder() -> None:
    binding = MelonDsMemoryBinding(
        cpu=MelonDsCpu.ARM9,
        address=MELONDS_MAIN_RAM_MIN_ADDRESS,
        pointer_offsets=(4, -8),
        max_bytes=256,
        decoder_id="utf16le-nul",
        terminator=b"\x00\x00",
    )

    assert binding.pointer_offsets == (4, -8)
    assert binding.max_bytes == 256


@pytest.mark.parametrize(
    ("overrides", "error", "message"),
    [
        (
            {"address": MELONDS_MAIN_RAM_MIN_ADDRESS - 1},
            ValueError,
            "address must be between",
        ),
        (
            {"address": MELONDS_MAIN_RAM_MAX_ADDRESS, "max_bytes": 2},
            ValueError,
            "direct read must stay inside",
        ),
        ({"pointer_offsets": [0]}, TypeError, "must be a tuple"),
        (
            {"pointer_offsets": (0, 0, 0, 0, 0)},
            ValueError,
            "at most 4",
        ),
        ({"max_bytes": 513}, ValueError, "max_bytes must be between"),
        (
            {"decoder_id": "C:/unsafe/custom.py"},
            ValueError,
            "not a supported built-in decoder",
        ),
        (
            {"decoder_id": "utf16le-nul", "terminator": b"\x00"},
            ValueError,
            "requires terminator 0000",
        ),
        ({"terminator": bytearray(b"\x00")}, TypeError, "immutable bytes"),
    ],
)
def test_melonds_memory_binding_rejects_out_of_contract_values(
    overrides: dict[str, object],
    error: type[Exception],
    message: str,
) -> None:
    values: dict[str, object] = {
        "cpu": MelonDsCpu.ARM9,
        "address": MELONDS_MAIN_RAM_MIN_ADDRESS,
    }
    values.update(overrides)

    with pytest.raises(error, match=message):
        MelonDsMemoryBinding(**values)  # type: ignore[arg-type]


def test_region_text_source_defaults_to_ocr_and_requires_engine_binding() -> None:
    assert RegionTextSource() == RegionTextSource(
        kind=TextSourceKind.SCREEN_OCR,
        fallback_to_ocr=True,
    )

    with pytest.raises(ValueError, match="requires a melonDS memory binding"):
        RegionTextSource(kind=TextSourceKind.MELONDS_GDB)
    with pytest.raises(ValueError, match="must not contain a melonDS binding"):
        RegionTextSource(
            melon_ds=MelonDsMemoryBinding(
                cpu=MelonDsCpu.ARM7,
                address=MELONDS_MAIN_RAM_MIN_ADDRESS,
            )
        )
