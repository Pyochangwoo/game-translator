from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from game_translator.infrastructure.packaging.check import run_packaging_check
from game_translator.infrastructure.packaging.resources import InstallResourceLocator


def run_packaging_check_command(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="GameTranslator.exe",
        description="Verify a packaged release without starting Qt or loading models.",
    )
    parser.add_argument("--packaging-check", action="store_true", required=True)
    parser.add_argument("--no-model-load", action="store_true", required=True)
    parser.add_argument(
        "--install-root",
        type=Path,
        default=None,
        help=argparse.SUPPRESS,
    )
    arguments = parser.parse_args(argv)
    del arguments.packaging_check, arguments.no_model_load

    resources = InstallResourceLocator.discover(
        install_root=arguments.install_root,
        packaged=True,
    )
    report = run_packaging_check(resources, require_release_eligible=False)
    sys.stdout.write(report.to_json() + "\n")
    return 0 if report.passed else 1


__all__ = ["run_packaging_check_command"]
