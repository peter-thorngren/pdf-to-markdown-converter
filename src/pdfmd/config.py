"""Centralised configuration.

Precedence (highest first): CLI options > environment variables (``PDFMD_*``)
> ``.env`` file > TOML config file > built-in defaults.

The TOML file is located via ``PDFMD_CONFIG_FILE`` or, if unset, ``./pdfmd.toml``
and then ``<user config dir>/config.toml`` (the user config directory already
includes ``pdfmd``).
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, ClassVar, Literal

import typer
from pydantic import Field, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

from pdfmd import APP_NAME

# The only OAuth scope the application ever requests: full read/write Drive
# access. It is a constant, not a setting.
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
DRIVE_SCOPES: tuple[str, ...] = (DRIVE_SCOPE,)

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


def user_config_dir() -> Path:
    """Platform-appropriate per-user config directory (never inside the repo)."""
    return Path(typer.get_app_dir(APP_NAME))


def default_config_file() -> Path | None:
    env = os.environ.get("PDFMD_CONFIG_FILE")
    if env:
        return Path(env).expanduser()
    local = Path("pdfmd.toml")
    if local.is_file():
        return local
    user = user_config_dir() / "config.toml"
    return user if user.is_file() else None


class Settings(BaseSettings):
    """Application settings. See docs/configuration.html for the reference."""

    model_config = SettingsConfigDict(
        env_prefix="PDFMD_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        validate_default=True,
    )

    _toml_file: ClassVar[Path | None] = None

    output_dir: Path = Field(default=Path("output"), description="Local output root directory")
    converted_subdir: str = Field(default="converted", description="Subdirectory for Markdown")
    reports_subdir: str = Field(default="reports", description="Subdirectory for quality reports")
    manifests_subdir: str = Field(default="manifests", description="Subdirectory for manifests")
    logs_subdir: str = Field(default="logs", description="Subdirectory for log files")
    temp_dir: Path | None = Field(default=None, description="Temp dir (default: system temp)")
    recursive: bool = False
    overwrite: bool = False
    ocr: bool = False
    ocr_language: str = Field(
        default="auto", description='Tesseract language(s), e.g. "swe", or "auto" to detect'
    )
    ocr_dpi: int = Field(default=300, ge=72, le=600)
    tesseract_cmd: Path | None = Field(
        default=None, description="Tesseract program (default: search PATH and usual folders)"
    )
    retain_downloads: bool = False
    drive_upload: bool = False
    drive_output_folder: str = Field(
        default="output", description="Drive subfolder (next to each PDF) for uploaded Markdown"
    )
    log_level: LogLevel = "INFO"
    write_log_file: bool = False
    write_manifest: bool = True
    page_markers: bool = True
    include_headers_footers: bool = True
    max_retries: int = Field(default=5, ge=1, le=10)
    credentials_file: Path = Field(
        default_factory=lambda: user_config_dir() / "credentials.json",
        description="Google OAuth client secrets JSON (never commit)",
    )
    token_file: Path = Field(
        default_factory=lambda: user_config_dir() / "token.json",
        description="Cached OAuth token (never commit)",
    )

    @field_validator(
        "converted_subdir",
        "reports_subdir",
        "manifests_subdir",
        "logs_subdir",
        "drive_output_folder",
    )
    @classmethod
    def _simple_subdir(cls, value: str) -> str:
        if not value or value in {".", ".."} or "/" in value or "\\" in value or ":" in value:
            raise ValueError("must be a single, plain directory name")
        return value

    @field_validator("temp_dir", "tesseract_cmd", mode="before")
    @classmethod
    def _blank_is_default(cls, value: Any) -> Any:
        """``PDFMD_TEMP_DIR=`` means "system temp", not the current directory."""
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("output_dir", "temp_dir", "tesseract_cmd", "credentials_file", "token_file")
    @classmethod
    def _expand_home(cls, value: Path | None) -> Path | None:
        return value.expanduser() if value is not None else None

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper(cls, value: Any) -> Any:
        return value.upper() if isinstance(value, str) else value

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings, dotenv_settings]
        if cls._toml_file is not None:
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=cls._toml_file))
        return tuple(sources)

    # ---- derived paths ----------------------------------------------------------

    @property
    def drive_scopes(self) -> tuple[str, ...]:
        return DRIVE_SCOPES

    @property
    def effective_temp_dir(self) -> Path:
        return self.temp_dir if self.temp_dir is not None else Path(tempfile.gettempdir())

    def public_dict(self) -> dict[str, Any]:
        """Non-sensitive view for ``pdfmd config show`` (no secrets, ever)."""
        data: dict[str, Any] = {}
        for name in type(self).model_fields:
            value = getattr(self, name)
            data[name] = str(value) if isinstance(value, Path) else value
        data["temp_dir"] = str(self.effective_temp_dir)
        data["credentials_file"] = f"{self.credentials_file} ({_presence(self.credentials_file)})"
        data["token_file"] = f"{self.token_file} ({_presence(self.token_file)})"
        data["google_drive_access"] = "read/write (" + ", ".join(DRIVE_SCOPES) + ")"
        data["config_file"] = str(type(self)._toml_file) if type(self)._toml_file else None
        return data


def _presence(path: Path) -> str:
    return "present" if path.is_file() else "missing"


def load_settings(config_file: Path | None = None, **overrides: Any) -> Settings:
    """Load settings, applying non-``None`` CLI overrides last."""
    toml = config_file if config_file is not None else default_config_file()
    if toml is not None and not toml.is_file():
        from pdfmd.utils.errors import ConfigurationError

        raise ConfigurationError(f"Config file not found: {toml}")
    Settings._toml_file = toml
    clean = {k: v for k, v in overrides.items() if v is not None}
    try:
        return Settings(**clean)
    except ValueError as exc:
        from pdfmd.utils.errors import ConfigurationError

        raise ConfigurationError(f"Invalid configuration: {exc}") from exc
