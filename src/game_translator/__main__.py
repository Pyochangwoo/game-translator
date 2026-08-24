from __future__ import annotations

import sys
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    arguments = tuple(sys.argv[1:] if argv is None else argv)
    if "--packaging-check" in arguments:
        from game_translator.infrastructure.packaging.command import (
            run_packaging_check_command,
        )

        return run_packaging_check_command(arguments)

    if arguments:
        message = "GameTranslator.exe: unrecognized arguments: " + " ".join(arguments)
        sys.stderr.write(message + "\n")
        return 2

    from game_translator.bootstrap.application import main as run_application

    return run_application()

if __name__ == "__main__":
    raise SystemExit(main())
