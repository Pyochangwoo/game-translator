from __future__ import annotations

import json
import os
from pathlib import Path

from game_translator.infrastructure.config.models import AppSettings


class JsonSettingsStore:
    def __init__(self, path: Path) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> AppSettings:
        if not self._path.exists():
            return AppSettings()
        payload = json.loads(self._path.read_text(encoding="utf-8"))
        return AppSettings.model_validate(payload)

    def save(self, settings: AppSettings) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(self._path.suffix + ".tmp")
        serialized = json.dumps(
            settings.model_dump(mode="json"),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        temporary.write_text(serialized + "\n", encoding="utf-8")
        os.replace(temporary, self._path)

