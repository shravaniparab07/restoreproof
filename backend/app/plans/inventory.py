"""Canonical immutable inventory of statically declared backup sources."""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from app.plans.compose_inspector import ComposeInventory, MountDeclaration, is_postgres_image
from app.plans.schema import BackupPlan


SOURCE_INVENTORY_VERSION = 1
SourceKind = Literal["postgres_database", "named_volume_mount"]
BackupMethod = Literal["pg_dump", "restic"]
BACKUP_METHOD_BY_SOURCE_KIND: dict[SourceKind, BackupMethod] = {
    "postgres_database": "pg_dump",
    "named_volume_mount": "restic",
}


class ImmutableModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class InventorySource(ImmutableModel):
    source_id: str
    source_kind: SourceKind
    service: str
    database: str | None = None
    database_user: str | None = None
    mount_path: str | None = None
    volume_name: str | None = None
    backup_method: BackupMethod | None = None
    disposition: Literal["covered", "uncovered", "unsupported", "ambiguous"]
    destinations: tuple[str, ...] = ()
    reason_code: str | None = None

    @model_validator(mode="after")
    def disposition_matches_method(self) -> "InventorySource":
        if self.disposition in {"covered", "uncovered"} and self.backup_method is None:
            raise ValueError("covered and uncovered sources require a supported backup method")
        if self.disposition == "unsupported" and self.backup_method is not None:
            raise ValueError("unsupported sources cannot advertise an executable backup method")
        if self.disposition in {"unsupported", "ambiguous"} and self.reason_code is None:
            raise ValueError("unsupported and ambiguous sources require a reason code")
        return self


class SourceInventory(ImmutableModel):
    version: Literal[1]
    project_id: str
    evidence_scope: Literal["compose_declarations"]
    sources: tuple[InventorySource, ...]
    inventory_hash: str


class SourceInventoryComparison(ImmutableModel):
    inventory_hash: str
    covered: tuple[str, ...]
    uncovered: tuple[str, ...]
    unsupported: tuple[str, ...]
    ambiguous: tuple[str, ...]


class _SourceCandidate:
    def __init__(
        self,
        source_kind: SourceKind,
        service: str,
        database: str | None = None,
        mount_path: str | None = None,
        volume_name: str | None = None,
        database_user: str | None = None,
        backup_method: BackupMethod | None = None,
        disposition: Literal["covered", "uncovered", "unsupported", "ambiguous"] = "uncovered",
        reason_code: str | None = None,
    ) -> None:
        self.source_kind = source_kind
        self.service = service
        self.database = database
        self.database_user = database_user
        self.mount_path = mount_path
        self.volume_name = volume_name
        self.backup_method = backup_method
        self.disposition = disposition
        self.reason_code = reason_code
        self.destinations: list[str] = []


def _source_id(project_id: str, candidate: _SourceCandidate) -> str:
    identity = {
        "project_id": project_id,
        "source_kind": candidate.source_kind,
        "service": candidate.service,
        "database": candidate.database,
        "mount_path": candidate.mount_path,
        "volume_name": candidate.volume_name,
    }
    raw = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"src_{hashlib.sha256(raw).hexdigest()[:24]}"


def _volume_support(
    service: str,
    mount: MountDeclaration,
    compose: ComposeInventory,
) -> tuple[BackupMethod | None, str | None]:
    if mount.source_type != "named_volume" or not mount.source_name:
        return None, "volume_source_unsupported"
    status = compose.named_volumes.get(mount.source_name)
    if status is None:
        return None, "volume_not_declared"
    if status == "external":
        return None, "external_volume_unsupported"
    if status == "unresolved":
        return None, "volume_ownership_unverifiable"
    if status == "unsupported":
        return None, "volume_driver_unsupported"
    declaration = compose.services[service]
    if is_postgres_image(declaration.image):
        return None, "postgres_data_volume_requires_native_backup"
    return BACKUP_METHOD_BY_SOURCE_KIND["named_volume_mount"], None


def _candidate_for_mount(
    service: str,
    mount: MountDeclaration,
    compose: ComposeInventory,
) -> _SourceCandidate:
    method, reason = _volume_support(service, mount, compose)
    disposition: Literal["covered", "uncovered", "unsupported", "ambiguous"] = (
        "uncovered" if reason is None else "unsupported"
    )
    return _SourceCandidate(
        "named_volume_mount",
        service,
        mount_path=mount.target,
        volume_name=mount.source_name if mount.source_type == "named_volume" else None,
        backup_method=method,
        disposition=disposition,
        reason_code=reason,
    )


def _canonical_source(candidate: _SourceCandidate, project_id: str) -> InventorySource:
    return InventorySource(
        source_id=_source_id(project_id, candidate),
        source_kind=candidate.source_kind,
        service=candidate.service,
        database=candidate.database,
        database_user=candidate.database_user,
        mount_path=candidate.mount_path,
        volume_name=candidate.volume_name,
        backup_method=candidate.backup_method,
        disposition=candidate.disposition,
        destinations=tuple(sorted(candidate.destinations)),
        reason_code=candidate.reason_code,
    )


def _inventory_hash(project_id: str, sources: tuple[InventorySource, ...]) -> str:
    payload = {
        "version": SOURCE_INVENTORY_VERSION,
        "project_id": project_id,
        "evidence_scope": "compose_declarations",
        "sources": [source.model_dump(mode="json") for source in sources],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def build_source_inventory(
    plan: BackupPlan,
    project_id: str,
    compose: ComposeInventory,
) -> SourceInventory:
    """Build inventory and coverage assignments without filesystem or Docker access."""
    candidates: list[_SourceCandidate] = []

    for service_name, service in sorted(compose.services.items()):
        if is_postgres_image(service.image):
            if service.database_name_unresolved:
                candidates.append(_SourceCandidate(
                    "postgres_database", service_name, backup_method=None,
                    disposition="unsupported", reason_code="database_name_unverifiable",
                ))
            elif service.database_name is None or service.database_user_unresolved or service.database_user is None:
                candidates.append(_SourceCandidate(
                    "postgres_database", service_name, backup_method=None,
                    disposition="unsupported", reason_code="database_connection_settings_unverifiable",
                ))
            else:
                candidates.append(_SourceCandidate(
                    "postgres_database", service_name, database=service.database_name,
                    database_user=service.database_user,
                    backup_method=BACKUP_METHOD_BY_SOURCE_KIND["postgres_database"],
                ))

        grouped: dict[str, list[MountDeclaration]] = defaultdict(list)
        for mount in service.mounts:
            if mount.source_type != "tmpfs":
                grouped[mount.target].append(mount)
        for target, mounts in sorted(grouped.items()):
            if is_postgres_image(service.image) and target == "/var/lib/postgresql/data":
                # PGDATA is internal database storage; the logical database source is inventoried above.
                # It is never exposed as a Restic file-volume source.
                continue
            if len(mounts) > 1:
                candidates.append(_SourceCandidate(
                    "named_volume_mount", service_name, mount_path=target,
                    disposition="ambiguous", reason_code="mount_ambiguous",
                ))
            else:
                candidates.append(_candidate_for_mount(service_name, mounts[0], compose))

    database_matches = [
        source for source in candidates
        if source.source_kind == "postgres_database"
        and source.service == plan.database.service
        and source.database == plan.database.database
    ]
    if len(database_matches) == 1:
        database_matches[0].destinations.append(plan.database.destination)
        if database_matches[0].disposition == "uncovered":
            database_matches[0].disposition = "covered"
    elif len(database_matches) > 1:
        for source in database_matches:
            source.disposition = "ambiguous"
            source.reason_code = "duplicate_source_definition"
            source.destinations.append(plan.database.destination)
    else:
        candidates.append(_SourceCandidate(
            "postgres_database",
            plan.database.service,
            database=plan.database.database,
            backup_method=None,
            disposition="unsupported",
            reason_code="database_source_missing",
        ))

    planned_mounts: dict[tuple[str, str], list[str]] = defaultdict(list)
    for source in plan.file_volumes:
        planned_mounts[(source.service, source.mount_path)].append(source.destination)
    for (service_name, mount_path), destinations in sorted(planned_mounts.items()):
        matches = [
            source for source in candidates
            if source.source_kind == "named_volume_mount"
            and source.service == service_name
            and source.mount_path == mount_path
        ]
        if len(matches) == 1:
            matches[0].destinations.extend(destinations)
            if len(destinations) > 1:
                matches[0].disposition = "ambiguous"
                matches[0].reason_code = "duplicate_volume_reference"
            elif matches[0].disposition == "uncovered":
                matches[0].disposition = "covered"
        elif not matches:
            candidates.append(_SourceCandidate(
                "named_volume_mount",
                service_name,
                mount_path=mount_path,
                backup_method=None,
                disposition="unsupported",
                reason_code="source_mount_missing",
            ))
        else:
            for match in matches:
                match.destinations.extend(destinations)
                match.disposition = "ambiguous"
                match.reason_code = "mount_ambiguous"

    assigned_by_volume: dict[str, list[_SourceCandidate]] = defaultdict(list)
    for source in candidates:
        if source.source_kind == "named_volume_mount" and source.volume_name and source.destinations:
            assigned_by_volume[source.volume_name].append(source)
    for assignments in assigned_by_volume.values():
        if len(assignments) > 1:
            for source in assignments:
                source.disposition = "ambiguous"
                source.reason_code = "duplicate_volume_reference"

    sources = tuple(sorted(
        (_canonical_source(candidate, project_id) for candidate in candidates),
        key=lambda source: source.source_id,
    ))
    return SourceInventory(
        version=SOURCE_INVENTORY_VERSION,
        project_id=project_id,
        evidence_scope="compose_declarations",
        sources=sources,
        inventory_hash=_inventory_hash(project_id, sources),
    )


def compare_source_inventory(inventory: SourceInventory) -> SourceInventoryComparison:
    """Return deterministic groups of source IDs by static coverage disposition."""
    groups: dict[str, list[str]] = {
        "covered": [],
        "uncovered": [],
        "unsupported": [],
        "ambiguous": [],
    }
    for source in inventory.sources:
        groups[source.disposition].append(source.source_id)
    return SourceInventoryComparison(
        inventory_hash=inventory.inventory_hash,
        covered=tuple(sorted(groups["covered"])),
        uncovered=tuple(sorted(groups["uncovered"])),
        unsupported=tuple(sorted(groups["unsupported"])),
        ambiguous=tuple(sorted(groups["ambiguous"])),
    )


__all__ = [
    "BACKUP_METHOD_BY_SOURCE_KIND",
    "InventorySource",
    "SourceInventory",
    "SourceInventoryComparison",
    "build_source_inventory",
    "compare_source_inventory",
]
