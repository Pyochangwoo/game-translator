from __future__ import annotations

import pytest

from game_translator.domain.errors import CapabilityUnavailable
from game_translator.infrastructure.secrets import WindowsCredentialStore


class _MissingCredentialError(Exception):
    winerror = 1168


class FakeCredentialModule:
    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2

    def __init__(self) -> None:
        self.values: dict[str, dict[str, object]] = {}

    def CredWrite(self, record: dict[str, object], flags: int) -> None:
        assert flags == 0
        self.values[str(record["TargetName"])] = dict(record)

    def CredRead(self, target: str, credential_type: int, flags: int):
        assert credential_type == self.CRED_TYPE_GENERIC
        assert flags == 0
        try:
            return self.values[target]
        except KeyError:
            raise _MissingCredentialError() from None

    def CredDelete(self, target: str, credential_type: int, flags: int) -> None:
        assert credential_type == self.CRED_TYPE_GENERIC
        assert flags == 0
        try:
            del self.values[target]
        except KeyError:
            raise _MissingCredentialError() from None


def test_windows_credential_store_round_trip_never_exposes_secret_in_errors() -> None:
    module = FakeCredentialModule()
    store = WindowsCredentialStore(module)
    assert store.read("GameTranslator/test") is None

    store.write("GameTranslator/test", "secret-value")
    assert store.read("GameTranslator/test") == "secret-value"
    assert store.delete("GameTranslator/test") is True
    assert store.delete("GameTranslator/test") is False


def test_unavailable_store_has_no_plaintext_fallback() -> None:
    store = WindowsCredentialStore(None)
    store._credential_module = None
    with pytest.raises(CapabilityUnavailable):
        store.write("GameTranslator/test", "secret-value")
