import json

from fastapi.testclient import TestClient

from app.main import app
from app.plans.compose_inspector import PROJECT_REGISTRY, ProjectContext


client = TestClient(app)
VALID_YAML = """\
version: 1
database:
  service: service-name-that-does-not-exist
  database: restoreproof
  method: logical_dump
  credential_env: POSTGRES_PASSWORD
  destination: database/restoreproof.dump
file_volumes:
  - service: missing-app
    mount_path: /app/data
    destination: files/app-data
"""


def post_yaml(document: str):
    return client.post("/api/backup-plans/validate", json={"yaml": document})


def test_validate_endpoint_returns_structural_success_without_claiming_sources_exist():
    response = post_yaml(VALID_YAML)

    assert response.status_code == 200
    assert response.json() == {
        "valid": True,
        "validation_scope": "schema_only",
        "schema_validation": "valid",
        "source_resolution": "not_performed",
        "compose_source_resolution": {
            "status": "not_requested",
            "inventory": None,
            "findings": [],
        },
        "source_inventory": None,
        "inventory_comparison": None,
        "inventory_coverage": "not_performed",
        "backup_execution": "not_started",
        "execution_started": False,
        "plan": {
            "version": 1,
            "database": {
                "service": "service-name-that-does-not-exist",
                "database": "restoreproof",
                "method": "logical_dump",
                "credential_env": "POSTGRES_PASSWORD",
                "destination": "database/restoreproof.dump",
            },
            "file_volumes": [
                {
                    "service": "missing-app",
                    "mount_path": "/app/data",
                    "destination": "files/app-data",
                }
            ],
        },
        "errors": [],
    }


def test_validate_endpoint_returns_structured_malformed_yaml_error():
    response = post_yaml("version: [1\n")

    assert response.status_code == 200
    body = response.json()
    assert body["valid"] is False
    assert body["execution_started"] is False
    assert body["plan"] is None
    assert body["errors"][0]["code"] == "malformed_yaml"
    assert "line" in body["errors"][0]["message"]


def test_validate_endpoint_reports_duplicate_keys_without_echoing_yaml_values():
    response = post_yaml("version: 1\nversion: PRIVATE_VALUE\n")
    body = response.json()

    assert body["valid"] is False
    assert body["errors"][0]["code"] == "duplicate_yaml_key"
    assert "PRIVATE_VALUE" not in response.text


def test_validate_endpoint_returns_field_level_errors_without_echoing_secret():
    unsafe = VALID_YAML.replace("credential_env: POSTGRES_PASSWORD", "credential_env: private-secret-value")
    body = post_yaml(unsafe).json()

    assert body["valid"] is False
    assert body["execution_started"] is False
    assert any(error["path"] == "database.credential_env" for error in body["errors"])
    assert "private-secret-value" not in str(body)


def test_validate_endpoint_rejects_unsafe_paths_and_duplicate_destinations():
    unsafe_path = post_yaml(VALID_YAML.replace("files/app-data", "../private")).json()
    duplicate_destination = post_yaml(VALID_YAML.replace("files/app-data", "database/restoreproof.dump")).json()

    assert unsafe_path["valid"] is False
    assert any(error["path"] == "file_volumes.0.destination" for error in unsafe_path["errors"])
    assert duplicate_destination["valid"] is False
    assert any("unique" in error["message"] for error in duplicate_destination["errors"])
    assert unsafe_path["execution_started"] is False
    assert duplicate_destination["execution_started"] is False


def test_request_shape_errors_are_sanitized():
    response = client.post(
        "/api/backup-plans/validate",
        json={"yaml": ["PRIVATE_VALUE"], "extra_secret": "PRIVATE_VALUE"},
    )

    assert response.status_code == 422
    assert "PRIVATE_VALUE" not in response.text
    assert all("input" not in error for error in response.json()["detail"])


def test_compose_resolution_is_only_run_for_registered_project_id(tmp_path, monkeypatch):
    compose_file = tmp_path / "compose.yaml"
    compose_file.write_text(
        """services:
  postgres:
    image: postgres:16
    environment:
      POSTGRES_DB: restoreproof
      POSTGRES_PASSWORD: API_PRIVATE_VALUE
  app:
    volumes:
      - app-state:/app/data
volumes:
  app-state: {}
""",
        encoding="utf-8",
    )
    monkeypatch.setitem(PROJECT_REGISTRY, "test-project", ProjectContext(tmp_path, compose_file))

    response = client.post(
        "/api/backup-plans/validate",
        json={
            "yaml": VALID_YAML.replace("service-name-that-does-not-exist", "postgres").replace("missing-app", "app"),
            "project_id": "test-project",
        },
    )
    body = response.json()

    assert body["valid"] is True, json.dumps(body, indent=2)
    assert body["schema_validation"] == "valid"
    assert body["compose_source_resolution"]["status"] == "declared"
    assert body["compose_source_resolution"]["inventory"]["declared_services"] == ["app", "postgres"]
    assert body["inventory_coverage"] == "complete"
    assert body["source_inventory"]["evidence_scope"] == "compose_declarations"
    assert len(body["source_inventory"]["inventory_hash"]) == 64
    assert len(body["inventory_comparison"]["covered"]) == 2
    assert body["backup_execution"] == "not_started"
    assert body["execution_started"] is False
    assert "API_PRIVATE_VALUE" not in response.text


def test_schema_valid_plan_can_fail_compose_resolution(tmp_path, monkeypatch):
    compose_file = tmp_path / "compose.yaml"
    compose_file.write_text(
        """services:
  postgres:
    image: postgres:16
    environment:
      POSTGRES_DB: restoreproof
  app: {}
volumes: {}
""",
        encoding="utf-8",
    )
    monkeypatch.setitem(PROJECT_REGISTRY, "test-project", ProjectContext(tmp_path, compose_file))

    body = client.post(
        "/api/backup-plans/validate",
        json={
            "yaml": VALID_YAML.replace("service-name-that-does-not-exist", "postgres").replace("missing-app", "app"),
            "project_id": "test-project",
        },
    ).json()

    assert body["schema_validation"] == "valid"
    assert body["source_resolution"] == "failed"
    assert body["valid"] is False
    assert any(error["code"] == "mount_missing" for error in body["errors"])


def test_declared_plan_sources_can_still_have_uncovered_compose_state(tmp_path, monkeypatch):
    compose_file = tmp_path / "compose.yaml"
    compose_file.write_text(
        """services:
  postgres:
    image: postgres:16
    environment:
      POSTGRES_DB: restoreproof
  app:
    volumes:
      - app-state:/app/data
  worker:
    volumes:
      - worker-state:/worker/data
volumes:
  app-state: {}
  worker-state: {}
""",
        encoding="utf-8",
    )
    monkeypatch.setitem(PROJECT_REGISTRY, "coverage-project", ProjectContext(tmp_path, compose_file))
    plan = VALID_YAML.replace("service-name-that-does-not-exist", "postgres").replace("missing-app", "app")

    body = client.post(
        "/api/backup-plans/validate",
        json={"yaml": plan, "project_id": "coverage-project"},
    ).json()

    assert body["source_resolution"] == "compose_declared"
    assert body["valid"] is False
    assert body["inventory_coverage"] == "incomplete"
    assert body["inventory_comparison"]["uncovered"]
    assert any(error["code"] == "source_uncovered" for error in body["errors"])


def test_unknown_project_returns_safe_finding_without_echoing_project_id():
    response = client.post(
        "/api/backup-plans/validate",
        json={"yaml": VALID_YAML, "project_id": "sensitive-project-token"},
    )
    body = response.json()

    assert body["schema_validation"] == "valid"
    assert body["source_resolution"] == "failed"
    assert body["errors"][0]["code"] == "project_not_registered"
    assert "sensitive-project-token" not in response.text


def test_request_cannot_supply_a_compose_path():
    response = client.post(
        "/api/backup-plans/validate",
        json={"yaml": VALID_YAML, "project_id": "restoreproof-demo", "compose_path": "C:\\private\\prod.yaml"},
    )

    assert response.status_code == 422
    assert "C:\\private" not in response.text


def test_schema_error_skips_compose_resolution():
    body = client.post(
        "/api/backup-plans/validate",
        json={"yaml": "version: 2", "project_id": "restoreproof-demo"},
    ).json()

    assert body["schema_validation"] == "invalid"
    assert body["compose_source_resolution"]["status"] == "skipped_schema_invalid"
    assert body["backup_execution"] == "not_started"


def test_registered_demo_compose_reports_its_missing_sample_upload_mount():
    plan = VALID_YAML.replace("service-name-that-does-not-exist", "postgres").replace(
        "missing-app", "sample-app"
    )
    body = client.post(
        "/api/backup-plans/validate",
        json={"yaml": plan, "project_id": "restoreproof-demo"},
    ).json()

    assert body["schema_validation"] == "valid"
    assert body["source_resolution"] == "failed"
    assert any(error["code"] == "mount_missing" for error in body["errors"])
    assert body["inventory_coverage"] == "incomplete"
    assert body["inventory_comparison"]["uncovered"]
    assert body["inventory_comparison"]["unsupported"]
    assert (
        body["source_inventory"]["inventory_hash"]
        == body["inventory_comparison"]["inventory_hash"]
    )
    assert "local-dev-only" not in str(body)
