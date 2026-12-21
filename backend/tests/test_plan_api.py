from fastapi.testclient import TestClient

from app.main import app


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
        "source_resolution": "not_performed",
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
