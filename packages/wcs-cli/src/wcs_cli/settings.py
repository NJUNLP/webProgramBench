"""One immutable configuration snapshot per CLI invocation."""

from __future__ import annotations

import io
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from dotenv import dotenv_values
from dotenv.parser import parse_stream


class SettingsError(ValueError):
    code = "settings_invalid"


@dataclass(frozen=True)
class Settings:
    cwd: Path
    values: Mapping[str, str | None]

    def __post_init__(self):
        object.__setattr__(self, "values", MappingProxyType(dict(self.values)))

    def require(self, key: str) -> str:
        value = self.values.get(key)
        if value is None or not value.strip():
            raise SettingsError(
                f"{self.cwd / '.env'}: required setting {key} is missing or empty"
            )
        return value.strip()

    def path(self, key: str) -> Path:
        value = self.require(key)
        if "$" in value or "~" in value or "{{" in value:
            raise SettingsError(f"{key}: expected an explicit path without expansion")
        try:
            return (self.cwd / value).resolve()
        except (OSError, ValueError, RuntimeError) as exc:
            raise SettingsError(f"{key}: invalid path") from exc


def load_settings(cwd: Path) -> Settings:
    path = cwd / ".env"
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if path.is_symlink():
            raise SettingsError(f"{path}: configuration cannot be read")
        return Settings(cwd, {})
    except (OSError, UnicodeError) as exc:
        raise SettingsError(f"{path}: configuration cannot be read") from exc
    for binding in parse_stream(io.StringIO(content)):
        if binding.error:
            raise SettingsError(
                f"{path}: invalid syntax at line {binding.original.line}"
            )
    return Settings(cwd, dotenv_values(stream=io.StringIO(content), interpolate=False))


invocation_settings: ContextVar[Settings] = ContextVar("wcs_invocation_settings")


def current_settings() -> Settings:
    """Business modules share the snapshot installed by run_cli."""
    return invocation_settings.get()
