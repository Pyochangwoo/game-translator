from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class AppPaths:
    root: Path
    config: Path
    data: Path
    logs: Path

    @classmethod
    def default(cls) -> AppPaths:
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        return cls.from_root(base / "GameTranslator")

    @classmethod
    def from_root(cls, root: Path) -> AppPaths:
        resolved = root.expanduser().resolve()
        return cls(
            root=resolved,
            config=resolved / "config",
            data=resolved / "data",
            logs=resolved / "logs",
        )

    def ensure(self) -> None:
        for directory in (self.root, self.config, self.data, self.logs):
            directory.mkdir(parents=True, exist_ok=True)

