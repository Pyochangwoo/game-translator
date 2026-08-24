from __future__ import annotations

import argparse
import os
from pathlib import Path

import pytest
from tools.benchmark_phase4_ocr import run


def _arguments(input_path: Path, output_path: Path) -> argparse.Namespace:
    return argparse.Namespace(
        input=input_path,
        output=output_path,
        region=[0, 0, 1, 1],
        expected="synthetic",
        models=["tiny"],
        samples=1,
        warmups=0,
        scale=1.0,
        confidence=0.2,
        device="cpu",
        dpi=96,
    )


@pytest.mark.parametrize("alias_kind", ["same_path", "hard_link"])
def test_report_output_cannot_alias_the_input_image(
    tmp_path: Path,
    alias_kind: str,
) -> None:
    input_path = tmp_path / "input.png"
    input_path.write_bytes(b"not decoded because alias validation runs first")
    output_path = input_path
    if alias_kind == "hard_link":
        output_path = tmp_path / "report.json"
        try:
            os.link(input_path, output_path)
        except OSError as error:  # pragma: no cover - filesystem capability
            pytest.skip(f"hard links are unavailable: {error}")

    with pytest.raises(ValueError, match="report path must differ"):
        run(_arguments(input_path, output_path))

    assert input_path.read_bytes() == b"not decoded because alias validation runs first"
