"""Read-only inspection of registered Docker Compose project declarations."""
from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from app.plans.schema import BackupPlan
from app.plans.yaml_utils import safe_load_unique_yaml

MAX_COMPOSE_BYTES = 1024 * 1024
PROJECT_ID = re.compile(r"^[a-z][a-z0-9-]{0,62}$")


@dataclass(frozen=True)
class ProjectContext:
    """Server-owned project location; API callers select only its ID."""

    root: Path
    compose_file: Path
    compose_project_name: str | None = None
    execution_enabled: bool = False


@dataclass(frozen=True)
class ComposeFinding:
    path: str
    code: str
    message: str


@dataclass(frozen=True)
class MountDeclaration:
    target: str
    source_type: str
    source_name: str | None = None


@dataclass
class ServiceDeclaration:
    image: str | None
    mounts: list[MountDeclaration] = field(default_factory=list)
    database_name: str | None = None
    database_name_unresolved: bool = False
    database_user: str | None = None
    database_user_unresolved: bool = False


@dataclass
class ComposeInventory:
    services: dict[str, ServiceDeclaration]
    named_volumes: dict[str, str]
    findings: list[ComposeFinding] = field(default_factory=list)

    def public_dict(self) -> dict[str, Any]:
        return {
            "declared_services": sorted(self.services),
            "declared_named_volumes": sorted(self.named_volumes),
            "mount_destinations": [
                {
                    "service": service_name,
                    "mount_path": mount.target,
                    "source_type": mount.source_type,
                }
                for service_name, service in sorted(self.services.items())
                for mount in sorted(service.mounts, key=lambda value: value.target)
            ],
        }


@dataclass
class ComposeResolution:
    project_id: str
    status: str
    inventory: ComposeInventory | None
    findings: list[ComposeFinding]

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "inventory": self.inventory.public_dict() if self.inventory else None,
            "findings": [asdict(finding) for finding in self.findings],
        }


_project_root = Path(__file__).resolve().parents[3]
PROJECT_REGISTRY: dict[str, ProjectContext] = {
    "restoreproof-demo": ProjectContext(
        _project_root,
        _project_root / "compose.yaml",
        compose_project_name="restoreproof-demo",
        execution_enabled=os.getenv("RESTOREPROOF_ENABLE_DEMO_BACKUPS") == "1",
    ),
}


def _finding(path: str, code: str, message: str) -> ComposeFinding:
    return ComposeFinding(path=path, code=code, message=message)


def _is_container_target(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith("/") or value == "/":
        return False
    if "\\" in value or "\x00" in value or any(ord(char) < 32 for char in value):
        return False
    return all(part not in {"", ".", ".."} for part in value[1:].split("/"))


def _mount_from_spec(spec: object, path: str) -> tuple[MountDeclaration | None, ComposeFinding | None]:
    if isinstance(spec, dict):
        mount_type = spec.get("type")
        target = spec.get("target")
        source = spec.get("source")
        if not isinstance(mount_type, str) or not _is_container_target(target):
            return None, _finding(path, "compose_mount_invalid", "Compose mount declaration is invalid.")
        if mount_type == "volume":
            source_type = "named_volume" if isinstance(source, str) and source else "anonymous_volume"
        elif mount_type == "bind":
            source_type = "bind"
        elif mount_type == "tmpfs":
            source_type = "tmpfs"
        else:
            source_type = "unsupported"
        return MountDeclaration(target, source_type, source if isinstance(source, str) else None), None

    if not isinstance(spec, str):
        return None, _finding(path, "compose_mount_invalid", "Compose mount declaration is invalid.")

    parts = spec.split(":")
    if len(parts) not in {2, 3}:
        return None, _finding(path, "compose_mount_invalid", "Compose mount declaration is invalid.")
    source, target = parts[0], parts[1]
    if len(parts) == 3 and parts[2] not in {"ro", "rw", "z", "Z", "cached", "delegated", "consistent"}:
        return None, _finding(path, "compose_mount_invalid", "Compose mount mode is unsupported.")
    if not _is_container_target(target):
        return None, _finding(path, "compose_mount_invalid", "Compose mount destination is invalid.")
    if not source:
        source_type = "anonymous_volume"
    elif (
        source.startswith(("/", "./", "../", "~/"))
        or "\\" in source
        or re.match(r"^[A-Za-z]:", source)
    ):
        source_type = "bind"
    else:
        source_type = "named_volume"
    return MountDeclaration(target, source_type, source or None), None


def _environment_value(config: dict[str, Any], name: str) -> tuple[str | None, bool]:
    """Read only the requested non-secret setting; never return it in findings."""
    environment = config.get("environment")
    if isinstance(environment, dict):
        if name not in environment:
            return None, False
        value = environment[name]
        if isinstance(value, str) and "$" not in value:
            return value, False
        return None, True
    if isinstance(environment, list):
        for entry in environment:
            if not isinstance(entry, str):
                continue
            if entry == name:
                return None, True
            if entry.startswith(f"{name}="):
                value = entry.split("=", 1)[1]
                if "$" in value:
                    return None, True
                return value, False
    if config.get("env_file") is not None:
        return None, True
    return None, False


def inspect_compose_document(document: str) -> ComposeInventory:
    """Parse a Compose document into declarations without interpolation or execution."""
    if len(document.encode("utf-8")) > MAX_COMPOSE_BYTES:
        raise ValueError("compose_document_too_large")
    data = safe_load_unique_yaml(document)
    if not isinstance(data, dict):
        raise TypeError("compose_document_not_mapping")

    raw_services = data.get("services")
    if not isinstance(raw_services, dict) or not raw_services:
        raise ValueError("compose_services_missing")
    raw_volumes = data.get("volumes", {})
    if not isinstance(raw_volumes, dict):
        raise TypeError("compose_volumes_invalid")

    volumes: dict[str, str] = {}
    findings: list[ComposeFinding] = []
    for name, config in raw_volumes.items():
        if not isinstance(name, str) or not name:
            findings.append(_finding("volumes", "compose_volume_invalid", "Compose volume declaration is invalid."))
            continue
        if config is None:
            volumes[name] = "managed"
        elif isinstance(config, dict):
            external = config.get("external", False)
            if external is True or isinstance(external, dict):
                volumes[name] = "external"
            elif external is False:
                driver = config.get("driver", "local")
                driver_options = config.get("driver_opts", {})
                if driver != "local" or driver_options not in ({}, None) or "name" in config:
                    volumes[name] = "unsupported"
                else:
                    volumes[name] = "managed"
            else:
                volumes[name] = "unresolved"
        else:
            findings.append(_finding(f"volumes.{name}", "compose_volume_invalid", "Compose volume declaration is invalid."))

    services: dict[str, ServiceDeclaration] = {}
    for name, config in raw_services.items():
        if not isinstance(name, str) or not name:
            findings.append(_finding("services", "compose_service_invalid", "Compose service declaration is invalid."))
            continue
        if not isinstance(config, dict):
            findings.append(_finding(f"services.{name}", "compose_service_invalid", "Compose service declaration is invalid."))
            continue
        image = config.get("image") if isinstance(config.get("image"), str) else None
        database_name, database_unresolved = _environment_value(config, "POSTGRES_DB")
        database_user, user_unresolved = _environment_value(config, "POSTGRES_USER")
        service = ServiceDeclaration(image, database_name=database_name,
                                     database_name_unresolved=database_unresolved,
                                     database_user=database_user or ("postgres" if not user_unresolved else None),
                                     database_user_unresolved=user_unresolved)
        raw_mounts = config.get("volumes", [])
        if not isinstance(raw_mounts, list):
            findings.append(_finding(f"services.{name}.volumes", "compose_mounts_invalid", "Compose service mounts are invalid."))
            raw_mounts = []
        for index, spec in enumerate(raw_mounts):
            mount, mount_finding = _mount_from_spec(spec, f"services.{name}.volumes.{index}")
            if mount is not None:
                service.mounts.append(mount)
            if mount_finding is not None:
                findings.append(mount_finding)
        services[name] = service

    return ComposeInventory(services, volumes, findings)


def _load_registered_document(project_id: str, registry: dict[str, ProjectContext]) -> tuple[str | None, ComposeFinding | None]:
    if not PROJECT_ID.fullmatch(project_id):
        return None, _finding("project_id", "project_id_invalid", "Project ID is invalid.")
    context = registry.get(project_id)
    if context is None:
        return None, _finding("project_id", "project_not_registered", "Project ID is not registered on this server.")
    try:
        root = context.root.resolve(strict=True)
    except (OSError, RuntimeError):
        return None, _finding("project_id", "project_context_unavailable", "Registered project context is unavailable.")
    candidate = context.compose_file if context.compose_file.is_absolute() else root / context.compose_file
    try:
        resolved_file = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        return None, _finding("compose", "compose_file_unavailable", "Registered Compose file is unavailable.")
    if not resolved_file.is_relative_to(root):
        return None, _finding("compose", "compose_file_outside_project", "Registered Compose file is outside its project boundary.")
    if not resolved_file.is_file():
        return None, _finding("compose", "compose_file_unavailable", "Registered Compose file is unavailable.")
    try:
        if resolved_file.stat().st_size > MAX_COMPOSE_BYTES:
            return None, _finding("compose", "compose_document_too_large", "Registered Compose document exceeds the 1 MiB limit.")
        document = resolved_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None, _finding("compose", "compose_file_unreadable", "Registered Compose file cannot be read as UTF-8.")
    return document, None


def is_postgres_image(image: str | None) -> bool:
    if not image or "$" in image:
        return False
    without_digest = image.split("@", 1)[0]
    final_component = without_digest.rsplit("/", 1)[-1]
    repository = final_component.split(":", 1)[0]
    return repository.lower() == "postgres"


def resolve_plan_sources(
    plan: BackupPlan,
    project_id: str,
    registry: dict[str, ProjectContext] | None = None,
) -> ComposeResolution:
    """Check plan sources against Compose declarations from a registered project."""
    contexts = PROJECT_REGISTRY if registry is None else registry
    document, load_finding = _load_registered_document(project_id, contexts)
    if load_finding is not None:
        return ComposeResolution(project_id, "failed", None, [load_finding])
    assert document is not None
    try:
        inventory = inspect_compose_document(document)
    except yaml.YAMLError as error:
        problem = getattr(error, "problem", "") or ""
        code = "compose_duplicate_key" if "duplicate mapping key" in problem else "compose_malformed_yaml"
        return ComposeResolution(
            project_id,
            "failed",
            None,
            [_finding("compose", code, "Registered Compose YAML is malformed or has duplicate keys.")],
        )
    except (ValueError, TypeError) as error:
        code = str(error) if str(error) in {
            "compose_document_too_large", "compose_document_not_mapping", "compose_services_missing",
            "compose_volumes_invalid",
        } else "compose_invalid"
        return ComposeResolution(project_id, "failed", None, [_finding("compose", code, "Registered Compose structure is invalid.")])

    findings = list(inventory.findings)
    database_path = "database.service"
    database_service = inventory.services.get(plan.database.service)
    if database_service is None:
        findings.append(_finding(database_path, "service_missing", "PostgreSQL service is not declared in Compose."))
    elif not is_postgres_image(database_service.image):
        findings.append(_finding(database_path, "postgres_service_unverifiable", "Service is not declared with a static PostgreSQL image."))
    else:
        if database_service.database_name_unresolved:
            findings.append(_finding("database.database", "database_name_unverifiable", "Database name cannot be verified without environment interpolation."))
        elif database_service.database_name is None:
            findings.append(_finding("database.database", "database_not_declared", "Database name is not explicitly declared by the PostgreSQL service."))
        elif database_service.database_name != plan.database.database:
            findings.append(_finding("database.database", "database_name_mismatch", "Plan database does not match the Compose PostgreSQL database declaration."))

    references: set[tuple[str, str]] = set()
    named_volume_references: set[str] = set()
    for index, source in enumerate(plan.file_volumes):
        path = f"file_volumes.{index}"
        reference = (source.service, source.mount_path)
        if reference in references:
            findings.append(_finding(path, "duplicate_volume_reference", "File volume source is referenced more than once."))
            continue
        references.add(reference)
        service = inventory.services.get(source.service)
        if service is None:
            findings.append(_finding(f"{path}.service", "service_missing", "File source service is not declared in Compose."))
            continue
        matching = [mount for mount in service.mounts if mount.target == source.mount_path]
        if not matching:
            findings.append(_finding(f"{path}.mount_path", "mount_missing", "File source mount destination is not declared by this service."))
            continue
        if len(matching) > 1:
            findings.append(_finding(f"{path}.mount_path", "mount_ambiguous", "More than one Compose mount uses this destination."))
            continue
        mount = matching[0]
        if mount.source_type != "named_volume":
            findings.append(_finding(f"{path}.mount_path", "volume_source_unsupported", "Only declared named-volume sources are supported for file backup plans."))
            continue
        if mount.source_name not in inventory.named_volumes:
            findings.append(_finding(f"{path}.mount_path", "volume_not_declared", "Named volume source is not declared in the Compose project."))
            continue
        volume_status = inventory.named_volumes[mount.source_name]
        if volume_status == "managed" and mount.source_name in named_volume_references:
            findings.append(_finding(f"{path}.mount_path", "duplicate_volume_reference", "Named volume source is referenced more than once."))
        elif volume_status == "managed":
            named_volume_references.add(mount.source_name)
        elif volume_status == "external":
            findings.append(_finding(f"{path}.mount_path", "external_volume_unsupported", "External named volumes are not accepted as project-owned sources."))
        elif volume_status == "unresolved":
            findings.append(_finding(f"{path}.mount_path", "volume_ownership_unverifiable", "Named volume ownership cannot be verified from static Compose declarations."))
        elif volume_status == "unsupported":
            findings.append(_finding(f"{path}.mount_path", "volume_driver_unsupported", "Only local Compose-managed named volumes without host driver options are supported."))

    status = "declared" if not findings else "failed"
    return ComposeResolution(project_id, status, inventory, findings)


__all__ = [
    "PROJECT_REGISTRY",
    "ComposeFinding",
    "ComposeInventory",
    "ComposeResolution",
    "ProjectContext",
    "inspect_compose_document",
    "is_postgres_image",
    "resolve_plan_sources",
]
