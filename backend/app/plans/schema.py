"""Strict, non-executing backup-plan schema and YAML parser."""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from app.plans.yaml_utils import safe_load_unique_yaml


SERVICE_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$")
DATABASE_NAME = re.compile(r"^[a-zA-Z0-9_][a-zA-Z0-9_$-]{0,62}$")
ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]{0,127}$")
RelativePath = Annotated[str, StringConstraints(min_length=1, max_length=240)]


def _validate_relative_posix_path(value: str) -> str:
    """Accept normalized artifact-relative paths only, never host paths."""
    if "\x00" in value or "\\" in value or value.startswith("/"):
        raise ValueError("must be a relative POSIX path, not a host path")
    if re.match(r"^[A-Za-z]:", value) or value.startswith("//"):
        raise ValueError("must not be a drive-qualified or network host path")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("must not contain empty, '.' or '..' path segments")
    if any(any(ord(char) < 32 for char in part) for part in parts):
        raise ValueError("must not contain control characters")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PostgreSQLSource(StrictModel):
    service: str
    database: str
    method: Literal["logical_dump"]
    credential_env: str
    destination: RelativePath

    @field_validator("service")
    @classmethod
    def service_is_compose_identifier(cls, value: str) -> str:
        if not SERVICE_NAME.fullmatch(value):
            raise ValueError("must be a valid Compose service identifier")
        return value

    @field_validator("database")
    @classmethod
    def database_is_valid(cls, value: str) -> str:
        if not DATABASE_NAME.fullmatch(value):
            raise ValueError("must be a PostgreSQL database name")
        return value

    @field_validator("credential_env")
    @classmethod
    def credential_is_reference_only(cls, value: str) -> str:
        if not ENV_NAME.fullmatch(value):
            raise ValueError("must name an environment variable; secret values are forbidden")
        return value

    @field_validator("destination")
    @classmethod
    def destination_is_safe(cls, value: str) -> str:
        return _validate_relative_posix_path(value)


class FileVolumeSource(StrictModel):
    service: str
    mount_path: str
    destination: RelativePath

    @field_validator("service")
    @classmethod
    def service_is_compose_identifier(cls, value: str) -> str:
        if not SERVICE_NAME.fullmatch(value):
            raise ValueError("must be a valid Compose service identifier")
        return value

    @field_validator("mount_path")
    @classmethod
    def mount_is_safe_container_path(cls, value: str) -> str:
        if not value.startswith("/") or value == "/":
            raise ValueError("must be a non-root absolute path inside the container")
        if "\\" in value or "\x00" in value or any(ord(char) < 32 for char in value):
            raise ValueError("must be a normalized POSIX container path")
        if any(part in {"", ".", ".."} for part in value[1:].split("/")):
            raise ValueError("must not contain empty, '.' or '..' path segments")
        return value

    @field_validator("destination")
    @classmethod
    def destination_is_safe(cls, value: str) -> str:
        return _validate_relative_posix_path(value)


class BackupPlan(StrictModel):
    version: Literal[1]
    database: PostgreSQLSource
    file_volumes: list[FileVolumeSource] = Field(min_length=1, max_length=64)

    @field_validator("version", mode="before")
    @classmethod
    def version_must_be_an_integer(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("version must be an integer")
        return value

    @model_validator(mode="after")
    def destinations_are_unique(self) -> "BackupPlan":
        destinations = [self.database.destination, *(source.destination for source in self.file_volumes)]
        if len(set(destinations)) != len(destinations):
            raise ValueError("backup destinations must be unique")
        return self


def parse_backup_plan_yaml(document: str) -> BackupPlan:
    """Parse and validate YAML only. This function does not inspect Compose or execute backups."""
    if not isinstance(document, str):
        raise TypeError("backup plan document must be text")
    if len(document.encode("utf-8")) > 64 * 1024:
        raise ValueError("backup plan YAML exceeds the 65536-byte limit")
    raw = safe_load_unique_yaml(document)
    if not isinstance(raw, dict):
        raise ValueError("backup plan YAML must contain a mapping")
    return BackupPlan.model_validate(raw)


__all__ = ["BackupPlan", "FileVolumeSource", "PostgreSQLSource", "ValidationError", "parse_backup_plan_yaml"]
