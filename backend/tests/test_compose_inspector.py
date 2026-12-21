import json

from app.plans.compose_inspector import (
    ProjectContext,
    inspect_compose_document,
    resolve_plan_sources,
)
from app.plans.schema import BackupPlan


COMPOSE_YAML = """\
services:
  postgres:
    image: postgres:16
    environment:
      POSTGRES_DB: restoreproof
      POSTGRES_PASSWORD: compose-private-value
  app:
    volumes:
      - app-data:/app/data:rw
volumes:
  app-data: {}
"""


def plan_data() -> dict:
    return {
        "version": 1,
        "database": {
            "service": "postgres",
            "database": "restoreproof",
            "method": "logical_dump",
            "credential_env": "POSTGRES_PASSWORD",
            "destination": "database/restoreproof.dump",
        },
        "file_volumes": [
            {"service": "app", "mount_path": "/app/data", "destination": "files/app-data"}
        ],
    }


def register_fixture(tmp_path, document: str = COMPOSE_YAML) -> dict[str, ProjectContext]:
    compose_file = tmp_path / "compose.yaml"
    compose_file.write_text(document, encoding="utf-8")
    return {"fixture": ProjectContext(tmp_path, compose_file)}


def test_inspector_lists_services_named_volumes_and_mount_destinations():
    inventory = inspect_compose_document(COMPOSE_YAML)

    assert set(inventory.services) == {"postgres", "app"}
    assert set(inventory.named_volumes) == {"app-data"}
    assert inventory.public_dict()["mount_destinations"] == [
        {"service": "app", "mount_path": "/app/data", "source_type": "named_volume"}
    ]
    assert "compose-private-value" not in json.dumps(inventory.public_dict())


def test_resolver_accepts_valid_postgresql_service_and_named_file_volume(tmp_path):
    registry = {"fixture": ProjectContext(tmp_path, tmp_path / "compose.yaml")}
    (tmp_path / "compose.yaml").write_text(COMPOSE_YAML, encoding="utf-8")

    result = resolve_plan_sources(BackupPlan.model_validate(plan_data()), "fixture", registry)

    assert result.status == "declared"
    assert result.findings == []
    assert result.inventory is not None


def test_resolver_reports_missing_postgresql_and_file_services(tmp_path):
    document = COMPOSE_YAML.replace("  postgres:\n", "  database-service:\n").replace("  app:\n", "  api-service:\n")
    registry = register_fixture(tmp_path, document)

    result = resolve_plan_sources(BackupPlan.model_validate(plan_data()), "fixture", registry)

    assert result.status == "failed"
    assert {finding.code for finding in result.findings} >= {"service_missing"}
    assert {finding.path for finding in result.findings} >= {"database.service", "file_volumes.0.service"}


def test_resolver_reports_missing_mount_for_schema_valid_plan(tmp_path):
    document = COMPOSE_YAML.replace("/app/data", "/app/other")
    registry = register_fixture(tmp_path, document)
    plan = BackupPlan.model_validate(plan_data())

    result = resolve_plan_sources(plan, "fixture", registry)

    assert result.status == "failed"
    assert any(finding.code == "mount_missing" for finding in result.findings)


def test_resolver_rejects_bind_mount_without_opening_or_echoing_host_path(tmp_path):
    document = COMPOSE_YAML.replace("app-data:/app/data:rw", "../outside/private:/app/data:ro")
    registry = register_fixture(tmp_path, document)

    result = resolve_plan_sources(BackupPlan.model_validate(plan_data()), "fixture", registry)
    serialized = json.dumps(result.as_dict())

    assert any(finding.code == "volume_source_unsupported" for finding in result.findings)
    assert "../outside/private" not in serialized
    assert "compose-private-value" not in serialized


def test_resolver_rejects_duplicate_plan_volume_references(tmp_path):
    registry = register_fixture(tmp_path)
    data = plan_data()
    data["file_volumes"].append(
        {"service": "app", "mount_path": "/app/data", "destination": "files/duplicate"}
    )

    result = resolve_plan_sources(BackupPlan.model_validate(data), "fixture", registry)

    assert any(finding.code == "duplicate_volume_reference" for finding in result.findings)


def test_resolver_rejects_same_named_volume_referenced_through_two_mounts(tmp_path):
    document = COMPOSE_YAML.replace(
        "volumes:\n  app-data: {}",
        "  worker:\n    volumes:\n      - app-data:/worker/data\nvolumes:\n  app-data: {}",
    )
    registry = register_fixture(tmp_path, document)
    data = plan_data()
    data["file_volumes"].append(
        {"service": "worker", "mount_path": "/worker/data", "destination": "files/worker-data"}
    )

    result = resolve_plan_sources(BackupPlan.model_validate(data), "fixture", registry)

    assert any(finding.code == "duplicate_volume_reference" for finding in result.findings)


def test_resolver_reports_ambiguous_compose_mount_destination(tmp_path):
    document = COMPOSE_YAML.replace(
        "      - app-data:/app/data:rw",
        "      - app-data:/app/data:rw\n      - app-data:/app/data:ro",
    )
    registry = register_fixture(tmp_path, document)

    result = resolve_plan_sources(BackupPlan.model_validate(plan_data()), "fixture", registry)

    assert any(finding.code == "mount_ambiguous" for finding in result.findings)


def test_inspector_rejects_duplicate_and_malformed_compose_yaml():
    import pytest
    import yaml

    duplicate = "services:\n  app: {}\n  app: {}\n"
    malformed = "services: [app\n"

    with pytest.raises(yaml.YAMLError):
        inspect_compose_document(duplicate)
    with pytest.raises(yaml.YAMLError):
        inspect_compose_document(malformed)


def test_resolver_rejects_compose_path_outside_registered_project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside-compose.yaml"
    outside.write_text(COMPOSE_YAML, encoding="utf-8")
    registry = {"fixture": ProjectContext(root, outside)}

    result = resolve_plan_sources(BackupPlan.model_validate(plan_data()), "fixture", registry)

    assert result.status == "failed"
    assert result.findings[0].code == "compose_file_outside_project"
    assert str(tmp_path) not in json.dumps(result.as_dict())


def test_resolver_rejects_unsupported_postgresql_image(tmp_path):
    registry = register_fixture(tmp_path, COMPOSE_YAML.replace("postgres:16", "mysql:8"))

    result = resolve_plan_sources(BackupPlan.model_validate(plan_data()), "fixture", registry)

    assert any(finding.code == "postgres_service_unverifiable" for finding in result.findings)


def test_resolver_does_not_interpolate_postgresql_environment(tmp_path):
    document = COMPOSE_YAML.replace("POSTGRES_DB: restoreproof", "POSTGRES_DB: ${DB_NAME:-restoreproof}")
    registry = register_fixture(tmp_path, document)

    result = resolve_plan_sources(BackupPlan.model_validate(plan_data()), "fixture", registry)

    assert any(finding.code == "database_name_unverifiable" for finding in result.findings)


def test_resolver_rejects_volume_driver_options_that_may_reference_host_paths(tmp_path):
    document = COMPOSE_YAML.replace("app-data: {}", "app-data:\n    driver_opts:\n      type: none\n      device: /private/host/data\n      o: bind")
    registry = register_fixture(tmp_path, document)

    result = resolve_plan_sources(BackupPlan.model_validate(plan_data()), "fixture", registry)
    serialized = json.dumps(result.as_dict())

    assert any(finding.code == "volume_driver_unsupported" for finding in result.findings)
    assert "/private/host/data" not in serialized


def test_resolver_rejects_external_named_volumes(tmp_path):
    document = COMPOSE_YAML.replace("app-data: {}", "app-data:\n    external: true")
    registry = register_fixture(tmp_path, document)

    result = resolve_plan_sources(BackupPlan.model_validate(plan_data()), "fixture", registry)

    assert any(finding.code == "external_volume_unsupported" for finding in result.findings)


def test_resolver_rejects_tmpfs_file_sources(tmp_path):
    document = COMPOSE_YAML.replace(
        "      - app-data:/app/data:rw",
        "      - type: tmpfs\n        target: /app/data",
    )
    registry = register_fixture(tmp_path, document)

    result = resolve_plan_sources(BackupPlan.model_validate(plan_data()), "fixture", registry)

    assert any(finding.code == "volume_source_unsupported" for finding in result.findings)
