import json
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.plans.compose_inspector import inspect_compose_document
from app.plans.inventory import build_source_inventory, compare_source_inventory
from app.plans.schema import BackupPlan


INVENTORY_COMPOSE = """\
services:
  postgres:
    image: postgres:16
    environment:
      POSTGRES_DB: restoreproof
      POSTGRES_PASSWORD: inventory-private-value
    volumes:
      - pg-data:/var/lib/postgresql/data
  app:
    volumes:
      - app-data:/app/data
      - app-cache:/app/cache
volumes:
  pg-data: {}
  app-data: {}
  app-cache: {}
"""


def make_plan(file_sources: list[dict] | None = None) -> BackupPlan:
    return BackupPlan.model_validate({
        "version": 1,
        "database": {
            "service": "postgres",
            "database": "restoreproof",
            "method": "logical_dump",
            "credential_env": "POSTGRES_PASSWORD",
            "destination": "database/restoreproof.dump",
        },
        "file_volumes": file_sources or [
            {"service": "app", "mount_path": "/app/data", "destination": "files/app-data"}
        ],
    })


def test_inventory_has_stable_ids_and_explicit_method_mapping():
    inventory = build_source_inventory(
        make_plan(), "fixture-project", inspect_compose_document(INVENTORY_COMPOSE)
    )
    sources = {
        (source.source_kind, source.service, source.database, source.mount_path): source
        for source in inventory.sources
    }

    database = sources[("postgres_database", "postgres", "restoreproof", None)]
    app_volume = sources[("named_volume_mount", "app", None, "/app/data")]

    assert database.backup_method == "pg_dump"
    assert database.disposition == "covered"
    assert app_volume.backup_method == "restic"
    assert app_volume.disposition == "covered"
    assert database.source_id.startswith("src_")
    assert len(database.source_id) == 28
    assert inventory.evidence_scope == "compose_declarations"


def test_inventory_and_hash_are_deterministic_across_compose_mapping_order():
    reordered = """\
services:
  app:
    volumes:
      - app-data:/app/data
      - app-cache:/app/cache
  postgres:
    image: postgres:16
    environment:
      POSTGRES_PASSWORD: another-private-value
      POSTGRES_DB: restoreproof
    volumes:
      - pg-data:/var/lib/postgresql/data
volumes:
  app-cache: {}
  app-data: {}
  pg-data: {}
"""
    plan = make_plan()
    first = build_source_inventory(plan, "fixture-project", inspect_compose_document(INVENTORY_COMPOSE))
    second = build_source_inventory(plan, "fixture-project", inspect_compose_document(reordered))

    assert first == second
    assert first.inventory_hash == second.inventory_hash
    assert len(first.inventory_hash) == 64


def test_inventory_is_immutable():
    inventory = build_source_inventory(
        make_plan(), "fixture-project", inspect_compose_document(INVENTORY_COMPOSE)
    )

    with pytest.raises(ValidationError):
        inventory.project_id = "changed"
    with pytest.raises(ValidationError):
        inventory.sources[0].service = "changed"


def test_comparison_reports_covered_uncovered_unsupported_and_ambiguous_sources():
    document = INVENTORY_COMPOSE.replace(
        "      - app-data:/app/data\n      - app-cache:/app/cache",
        "      - app-data:/app/data\n      - app-cache:/app/cache\n      - shared-data:/app/shared\n      - ./unsafe:/app/unsafe",
    ).replace(
        "  app:\n    volumes:",
        "  worker:\n    volumes:\n      - shared-data:/worker/shared\n  app:\n    volumes:",
    ).replace("  app-cache: {}", "  app-cache: {}\n  shared-data: {}")
    plan = make_plan([
        {"service": "app", "mount_path": "/app/data", "destination": "files/app-data"},
        {"service": "app", "mount_path": "/app/shared", "destination": "files/shared"},
        {"service": "worker", "mount_path": "/worker/shared", "destination": "files/worker-shared"},
    ])
    inventory = build_source_inventory(plan, "fixture-project", inspect_compose_document(document))
    comparison = compare_source_inventory(inventory)
    dispositions = {source.source_id: source.disposition for source in inventory.sources}

    assert comparison.covered
    assert comparison.uncovered
    assert comparison.unsupported
    assert comparison.ambiguous
    assert comparison.inventory_hash == inventory.inventory_hash
    grouped_ids = comparison.covered + comparison.uncovered + comparison.unsupported + comparison.ambiguous
    assert set(grouped_ids) == set(dispositions)


def test_duplicate_backup_assignments_are_marked_ambiguous():
    duplicate_plan = make_plan([
        {"service": "app", "mount_path": "/app/data", "destination": "files/one"},
        {"service": "app", "mount_path": "/app/data", "destination": "files/two"},
    ])
    inventory = build_source_inventory(
        duplicate_plan, "fixture-project", inspect_compose_document(INVENTORY_COMPOSE)
    )

    source = next(
        source for source in inventory.sources
        if source.service == "app" and source.mount_path == "/app/data"
    )
    assert source.disposition == "ambiguous"
    assert source.reason_code == "duplicate_volume_reference"
    assert source.destinations == ("files/one", "files/two")


def test_inventory_does_not_call_docker_or_access_host_filesystem_paths(monkeypatch):
    compose = inspect_compose_document(INVENTORY_COMPOSE.replace(
        "app-data:/app/data", "C:\\sensitive\\host:/app/data"
    ))

    def forbidden(*args, **kwargs):
        raise AssertionError("inventory generation attempted external or filesystem access")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    inventory = build_source_inventory(make_plan(), "fixture-project", compose)
    serialized = json.dumps(inventory.model_dump(mode="json"))

    assert "C:\\sensitive\\host" not in serialized
    assert "inventory-private-value" not in serialized
    bind_source = next(
        source for source in inventory.sources
        if source.service == "app" and source.mount_path == "/app/data"
    )
    assert bind_source.disposition == "unsupported"
