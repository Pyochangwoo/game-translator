from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from .generation import (
    generate_release_manifest,
    manifest_path_relative_to_root,
)
from .manifest import ReleaseManifestError, ReleaseTreeVerification, verify_release_tree


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m game_translator.infrastructure.packaging.cli",
        description="Generate or verify a strict Phase 18 release manifest.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    generate = commands.add_parser("generate", help="Generate and verify a staging manifest.")
    generate.add_argument("--root", type=Path, required=True)
    generate.add_argument("--metadata", type=Path, required=True)
    generate.add_argument("--output", type=Path, required=True)

    verify = commands.add_parser("verify", help="Verify a staging tree without model loading.")
    verify.add_argument("--root", type=Path, required=True)
    verify.add_argument("--manifest", type=Path, required=True)
    return parser


def _success_payload(
    *,
    command: str,
    manifest_path: str,
    result: ReleaseTreeVerification,
) -> dict[str, object]:
    return {
        "command": command,
        "component_ids": list(result.present_component_ids),
        "manifest": manifest_path,
        "ok": True,
        "release_eligible": result.manifest.release_eligible,
        "sku": result.manifest.sku,
        "verified_file_count": result.verified_file_count,
    }


def _write_json(stream: object, payload: dict[str, object]) -> None:
    print(
        json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
        file=stream,
    )


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    try:
        if arguments.command == "generate":
            result = generate_release_manifest(
                arguments.root,
                metadata_path=arguments.metadata,
                output_path=arguments.output,
            )
            manifest_relative_path = manifest_path_relative_to_root(
                arguments.root,
                arguments.output,
            )
        else:
            manifest_relative_path = manifest_path_relative_to_root(
                arguments.root,
                arguments.manifest,
            )
            result = verify_release_tree(
                arguments.root,
                manifest_relative_path=manifest_relative_path,
            )
    except ReleaseManifestError as error:
        _write_json(
            sys.stderr,
            {
                "command": arguments.command,
                "issues": list(error.issues),
                "ok": False,
            },
        )
        return 1

    _write_json(
        sys.stdout,
        _success_payload(
            command=arguments.command,
            manifest_path=manifest_relative_path,
            result=result,
        ),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
