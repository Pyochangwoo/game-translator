from __future__ import annotations

import math
from enum import StrEnum
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import PureWindowsPath
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from game_translator.domain.translation_settings import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
)


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class AiProviderMode(StrEnum):
    DISABLED = "DISABLED"
    LOCAL_BUNDLED = "LOCAL_BUNDLED"
    OPENAI_COMPATIBLE_EXTERNAL = "OPENAI_COMPATIBLE_EXTERNAL"


def _is_loopback_host(host: str) -> bool:
    if host.casefold() == "localhost":
        return True
    try:
        address = ip_address(host)
    except ValueError:
        return False
    if address.is_loopback:
        return True
    return (
        isinstance(address, IPv6Address)
        and isinstance(address.ipv4_mapped, IPv4Address)
        and address.ipv4_mapped.is_loopback
    )


class AiSettings(BaseModel):
    """Non-secret connection settings for an external OpenAI-compatible provider."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider_mode: AiProviderMode = AiProviderMode.DISABLED
    chat_completions_url: str = Field(default="", strict=True, max_length=2048)
    model: str = Field(default="", strict=True, max_length=256)
    timeout_seconds: float = Field(default=60.0, strict=True, gt=0.0, le=600.0)

    @field_validator("chat_completions_url")
    @classmethod
    def validate_chat_completions_url(cls, value: str) -> str:
        if not value:
            return value
        if (
            value != value.strip()
            or any(character.isspace() or ord(character) < 32 for character in value)
            or "\\" in value
            or "?" in value
            or "#" in value
        ):
            raise ValueError("chat_completions_url contains forbidden URL components")
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("chat_completions_url must be an absolute HTTP(S) URL")
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            raise ValueError("chat_completions_url must not contain credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("chat_completions_url must not contain query or fragment")
        host = parsed.hostname
        if host is None:
            raise ValueError("chat_completions_url must contain a host")
        try:
            _ = parsed.port
        except ValueError:
            raise ValueError("chat_completions_url contains an invalid port") from None
        if not parsed.path or parsed.path == "/":
            raise ValueError("chat_completions_url must contain the full endpoint path")
        if parsed.scheme == "http" and not _is_loopback_host(host):
            raise ValueError("plain HTTP is allowed only for a loopback host")
        return value

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        if value != value.strip() or any(ord(character) < 32 for character in value):
            raise ValueError("model must not contain surrounding whitespace or controls")
        return value

    @field_validator("timeout_seconds")
    @classmethod
    def validate_timeout_seconds(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("timeout_seconds must be finite")
        return value

    @model_validator(mode="after")
    def validate_external_provider(self) -> AiSettings:
        if self.provider_mode in {
            AiProviderMode.LOCAL_BUNDLED,
            AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
        }:
            if not self.chat_completions_url:
                raise ValueError("enabled provider requires chat_completions_url")
            if not self.model:
                raise ValueError("enabled provider requires model")
        if self.provider_mode is AiProviderMode.LOCAL_BUNDLED and (
            self.chat_completions_url != BUNDLED_LOCAL_CHAT_COMPLETIONS_URL
            or self.model != BUNDLED_LOCAL_MODEL_ALIAS
        ):
            raise ValueError("bundled provider requires the fixed local endpoint and alias")
        return self


class AppSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = Field(default=1, ge=1)
    log_level: LogLevel = LogLevel.INFO
    minimize_to_tray: bool = True
    log_ocr_text: bool = False
    database_filename: str = Field(default="game-translator.db", min_length=1)
    ai: AiSettings = Field(default_factory=AiSettings)

    @field_validator("database_filename")
    @classmethod
    def validate_database_filename(cls, value: str) -> str:
        windows_path = PureWindowsPath(value)
        if (
            value != value.strip()
            or value.endswith(".")
            or value in {".", ".."}
            or any(character in '<>:"/\\|?*' for character in value)
            or any(ord(character) < 32 for character in value)
            or windows_path.is_reserved()
        ):
            raise ValueError("database_filename must be a plain filename, not a path")
        return value


__all__ = [
    "BUNDLED_LOCAL_CHAT_COMPLETIONS_URL",
    "BUNDLED_LOCAL_MODEL_ALIAS",
    "AiProviderMode",
    "AiSettings",
    "AppSettings",
    "LogLevel",
]
