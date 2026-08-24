from __future__ import annotations

from typing import Protocol


class SecretStore(Protocol):
    @property
    def available(self) -> bool: ...

    def read(self, credential_id: str) -> str | None: ...

    def write(self, credential_id: str, secret: str) -> None: ...

    def delete(self, credential_id: str) -> bool: ...


__all__ = ["SecretStore"]
