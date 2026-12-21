import pytest
import yaml
from pydantic import ValidationError

from app.plans.schema import BackupPlan, parse_backup_plan_yaml


VALID_YAML = """\
version: 1
database:
  service: postgres
  database: restoreproof
  method: logical_dump
  credential_env: POSTGRES_PASSWORD
  destination: database/restoreproof.dump
file_volumes:
  - service: app
    mount_path: /app/data
    destination: files/app-data
"""


def valid_plan_data() -> dict:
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


def test_parser_accepts_valid_plan_and_normalizes_to_json_data():
    plan = parse_backup_plan_yaml(VALID_YAML)

    assert plan.version == 1
    assert plan.database.service == "postgres"
    assert plan.model_dump(mode="json") == valid_plan_data()


def test_parser_rejects_malformed_yaml():
    with pytest.raises(yaml.YAMLError):
        parse_backup_plan_yaml("version: [1\n")


def test_parser_rejects_duplicate_yaml_keys():
    with pytest.raises(yaml.constructor.ConstructorError, match="duplicate mapping key"):
        parse_backup_plan_yaml("version: 1\nversion: 1\n")


@pytest.mark.parametrize("version", [0, 2, "1", True])
def test_schema_rejects_invalid_versions_and_coercions(version):
    data = valid_plan_data()
    data["version"] = version

    with pytest.raises(ValidationError):
        BackupPlan.model_validate(data)


def test_schema_rejects_unsupported_database_method():
    data = valid_plan_data()
    data["database"]["method"] = "physical_copy"

    with pytest.raises(ValidationError):
        BackupPlan.model_validate(data)


@pytest.mark.parametrize(
    ("mutate", "path"),
    [
        (lambda data: data.pop("database"), "database"),
        (lambda data: data["database"].pop("credential_env"), "database.credential_env"),
        (lambda data: data["file_volumes"].clear(), "file_volumes"),
        (lambda data: data["database"].update(extra="rejected"), "database.extra"),
    ],
)
def test_schema_rejects_missing_required_fields_and_unknown_fields(mutate, path):
    data = valid_plan_data()
    mutate(data)

    with pytest.raises(ValidationError) as caught:
        BackupPlan.model_validate(data)

    assert any(".".join(map(str, error["loc"])) == path for error in caught.value.errors())


@pytest.mark.parametrize(
    ("section", "field"),
    [
        ("database", "service"),
        ("database", "database"),
        ("database", "method"),
        ("database", "destination"),
        ("file_volume", "service"),
        ("file_volume", "mount_path"),
        ("file_volume", "destination"),
    ],
)
def test_schema_rejects_each_missing_source_field(section: str, field: str):
    data = valid_plan_data()
    source = data["database"] if section == "database" else data["file_volumes"][0]
    del source[field]

    with pytest.raises(ValidationError) as caught:
        BackupPlan.model_validate(data)

    expected = f"database.{field}" if section == "database" else f"file_volumes.0.{field}"
    assert any(".".join(map(str, error["loc"])) == expected for error in caught.value.errors())


@pytest.mark.parametrize("service", ["../postgres", "bad service", "", "a" * 64])
def test_schema_rejects_invalid_compose_service_identifiers(service: str):
    data = valid_plan_data()
    data["database"]["service"] = service

    with pytest.raises(ValidationError):
        BackupPlan.model_validate(data)


@pytest.mark.parametrize(
    "destination",
    [
        "/etc/passwd",
        "C:/private/file",
        "C:\\private\\file",
        "//server/share",
        "..",
        "../outside",
        "files/../outside",
        "files//data",
        "files/./data",
        "files\\data",
        "files/\x00data",
    ],
)
def test_schema_rejects_unsafe_artifact_paths(destination: str):
    data = valid_plan_data()
    data["file_volumes"][0]["destination"] = destination

    with pytest.raises(ValidationError):
        BackupPlan.model_validate(data)


@pytest.mark.parametrize("mount_path", ["/", "/app/../etc", "/app//data", "app/data", "/app\\data"])
def test_schema_rejects_unsafe_container_mount_paths(mount_path: str):
    data = valid_plan_data()
    data["file_volumes"][0]["mount_path"] = mount_path

    with pytest.raises(ValidationError):
        BackupPlan.model_validate(data)


def test_schema_rejects_duplicate_database_and_file_destinations():
    data = valid_plan_data()
    data["file_volumes"][0]["destination"] = data["database"]["destination"]

    with pytest.raises(ValidationError, match="destinations must be unique"):
        BackupPlan.model_validate(data)


def test_schema_rejects_duplicate_file_destinations():
    data = valid_plan_data()
    data["file_volumes"].append(
        {"service": "worker", "mount_path": "/worker/data", "destination": "files/app-data"}
    )

    with pytest.raises(ValidationError, match="destinations must be unique"):
        BackupPlan.model_validate(data)


def test_yaml_parser_rejects_documents_over_65536_utf8_bytes():
    with pytest.raises(ValueError, match="65536-byte limit"):
        parse_backup_plan_yaml("#" + ("x" * 65536))


def test_yaml_parser_rejects_non_mapping_document():
    with pytest.raises(ValueError, match="must contain a mapping"):
        parse_backup_plan_yaml("- version\n- 1\n")
