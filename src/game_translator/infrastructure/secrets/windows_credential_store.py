from __future__ import annotations

import sys
from typing import Any

from game_translator.domain.errors import CapabilityUnavailable

_MAX_CREDENTIAL_ID_CHARS = 256
_MAX_SECRET_BYTES = 2_560


def _credential_id(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("credential_id must be a string.")
    if not value or value != value.strip() or len(value) > _MAX_CREDENTIAL_ID_CHARS:
        raise ValueError("credential_id must be non-empty and at most 256 characters.")
    if any(ord(character) < 32 for character in value):
        raise ValueError("credential_id must not contain controls.")
    return value


class WindowsCredentialStore:
    """Store API keys only as Windows Generic Credentials."""

    def __init__(self, credential_module: Any | None = None) -> None:
        self._credential_module = credential_module
        if credential_module is None and sys.platform == "win32":
            try:
                import win32cred
            except ImportError:
                self._credential_module = None
            else:
                self._credential_module = win32cred

    @property
    def available(self) -> bool:
        return self._credential_module is not None

    def read(self, credential_id: str) -> str | None:
        target = _credential_id(credential_id)
        module = self._require_module()
        try:
            record = module.CredRead(target, module.CRED_TYPE_GENERIC, 0)
        except Exception as error:
            if self._not_found(error):
                return None
            raise RuntimeError("Windows Credential Manager read failed.") from None
        blob = record.get("CredentialBlob")
        if isinstance(blob, str):
            secret = blob
        elif isinstance(blob, bytes):
            try:
                secret = blob.decode("utf-16-le")
            except UnicodeError:
                raise RuntimeError(
                    "Windows Credential Manager returned an invalid credential."
                ) from None
        else:
            raise RuntimeError("Windows Credential Manager returned an invalid credential.")
        return secret or None

    def write(self, credential_id: str, secret: str) -> None:
        target = _credential_id(credential_id)
        if not isinstance(secret, str):
            raise TypeError("secret must be a string.")
        if not secret or secret != secret.strip():
            raise ValueError("secret must be non-empty without surrounding whitespace.")
        encoded = secret.encode("utf-16-le")
        if len(encoded) > _MAX_SECRET_BYTES:
            raise ValueError("secret exceeds the Windows credential size limit.")
        module = self._require_module()
        try:
            module.CredWrite(
                {
                    "Type": module.CRED_TYPE_GENERIC,
                    "TargetName": target,
                    "CredentialBlob": encoded,
                    "Persist": module.CRED_PERSIST_LOCAL_MACHINE,
                    "UserName": "Game Translator",
                    "Comment": "Game Translator API key",
                },
                0,
            )
        except Exception:
            raise RuntimeError("Windows Credential Manager write failed.") from None

    def delete(self, credential_id: str) -> bool:
        target = _credential_id(credential_id)
        module = self._require_module()
        try:
            module.CredDelete(target, module.CRED_TYPE_GENERIC, 0)
        except Exception as error:
            if self._not_found(error):
                return False
            raise RuntimeError("Windows Credential Manager delete failed.") from None
        return True

    def _require_module(self) -> Any:
        if self._credential_module is None:
            raise CapabilityUnavailable(
                "credential-store",
                "Windows Credential Manager is unavailable; plaintext fallback is disabled.",
            )
        return self._credential_module

    @staticmethod
    def _not_found(error: BaseException) -> bool:
        if getattr(error, "winerror", None) == 1168:
            return True
        return bool(error.args) and error.args[0] == 1168


__all__ = ["WindowsCredentialStore"]
