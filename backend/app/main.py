from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError

from app.demo import run_demo
from app.plans.compose_inspector import resolve_plan_sources
from app.plans.schema import parse_backup_plan_yaml

app = FastAPI(title="RestoreProof API", version="0.1.0")


class DemoRequest(BaseModel):
    fault: str = "missing_uploads"


class BackupPlanValidationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    yaml: str
    project_id: str | None = None


def _safe_field_path(location: tuple[Any, ...], error_type: str) -> str:
    known_fields = {
        "version", "database", "service", "method", "credential_env", "destination",
        "file_volumes", "mount_path", "yaml", "project_id",
    }
    parts: list[str] = []
    for index, item in enumerate(location):
        if isinstance(item, int):
            parts.append(str(item))
        elif isinstance(item, str) and item in known_fields:
            parts.append(item)
        elif error_type == "extra_forbidden" and index == len(location) - 1:
            break
        else:
            break
    return ".".join(parts) if parts else "$"


def _schema_errors(error: ValidationError) -> list[dict[str, str]]:
    result = []
    for item in error.errors(include_input=False, include_context=False, include_url=False):
        error_type = str(item["type"])
        result.append({
            "path": _safe_field_path(tuple(item["loc"]), error_type),
            "code": error_type,
            "message": str(item["msg"]),
        })
    return result


@app.exception_handler(RequestValidationError)
async def sanitized_request_validation_error(
    request: Request, error: RequestValidationError
) -> JSONResponse:
    del request
    details = []
    for item in error.errors():
        error_type = str(item.get("type", "invalid_request"))
        location = tuple(item.get("loc", ()))
        if location and location[0] == "body":
            location = location[1:]
        details.append({
            "path": _safe_field_path(location, error_type),
            "code": error_type,
            "message": str(item.get("msg", "Invalid request.")),
        })
    return JSONResponse(status_code=422, content={"detail": details})


def _yaml_error(error: yaml.YAMLError) -> dict[str, str]:
    mark = getattr(error, "problem_mark", None)
    location = f" near line {mark.line + 1}, column {mark.column + 1}" if mark else ""
    problem = getattr(error, "problem", "") or ""
    duplicate = "duplicate mapping key" in problem
    return {
        "path": "$",
        "code": "duplicate_yaml_key" if duplicate else "malformed_yaml",
        "message": ("Duplicate YAML mapping key" if duplicate else "Malformed YAML syntax") + location + ".",
    }


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/demo/run")
def demo(request: DemoRequest) -> dict:
    if request.fault not in {"missing_uploads", "missing_record", "missing_secret"}:
        raise HTTPException(400, "Unsupported demo fault")
    return run_demo(request.fault)


@app.post("/api/backup-plans/validate")
def validate_backup_plan(request: BackupPlanValidationRequest) -> dict[str, Any]:
    """Validate structure and optionally resolve sources from a registered Compose project."""
    try:
        plan = parse_backup_plan_yaml(request.yaml)
    except ValidationError as error:
        errors = _schema_errors(error)
    except yaml.YAMLError as error:
        errors = [_yaml_error(error)]
    except (ValueError, TypeError, UnicodeError) as error:
        message = str(error)
        if "65536-byte limit" in message:
            code, safe_message = "document_too_large", "YAML must not exceed 65536 UTF-8 bytes."
        elif "must contain a mapping" in message:
            code, safe_message = "expected_mapping", "YAML document must contain a mapping."
        else:
            code, safe_message = "invalid_document", "YAML document could not be validated."
        errors = [{"path": "$", "code": code, "message": safe_message}]
    else:
        if request.project_id is None:
            return {
                "valid": True,
                "validation_scope": "schema_only",
                "schema_validation": "valid",
                "source_resolution": "not_performed",
                "compose_source_resolution": {
                    "status": "not_requested",
                    "inventory": None,
                    "findings": [],
                },
                "backup_execution": "not_started",
                "execution_started": False,
                "plan": plan.model_dump(mode="json"),
                "errors": [],
            }
        resolution = resolve_plan_sources(plan, request.project_id)
        source_findings = [
            {"path": finding.path, "code": finding.code, "message": finding.message}
            for finding in resolution.findings
        ]
        return {
            "valid": resolution.status == "declared",
            "validation_scope": "schema_and_compose",
            "schema_validation": "valid",
            "source_resolution": "compose_declared" if resolution.status == "declared" else "failed",
            "compose_source_resolution": resolution.as_dict(),
            "backup_execution": "not_started",
            "execution_started": False,
            "plan": plan.model_dump(mode="json"),
            "errors": source_findings,
        }

    return {
        "valid": False,
        "validation_scope": "schema_only",
        "schema_validation": "invalid",
        "source_resolution": "not_performed",
        "compose_source_resolution": {
            "status": "skipped_schema_invalid",
            "inventory": None,
            "findings": [],
        },
        "backup_execution": "not_started",
        "execution_started": False,
        "plan": None,
        "errors": errors,
    }
