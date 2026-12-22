from typing import Any, Literal

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agent.recovery_loop import (
    create_persisted_proposal,
    execute_approved_proposal,
    run_synthetic_repair_demo,
)
from app.backup.executor import DockerBackupBackend, run_backup
from app.backup.restore import DockerRestoreBackend, run_restore
from app.demo import run_demo, run_recovery_verification_demo
from app.plans.compose_inspector import resolve_plan_sources
from app.plans.inventory import build_source_inventory, compare_source_inventory
from app.plans.schema import parse_backup_plan_yaml
from app.verifier.recovery_run import run_verification

app = FastAPI(title="RestoreProof API", version="0.1.0")


class DemoRequest(BaseModel):
    fault: str = "missing_uploads"


class BackupPlanValidationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    yaml: str
    project_id: str | None = None


class BackupRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    yaml: str
    project_id: str
    expected_inventory_hash: str


class RestoreRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backup_run_id: str


class VerificationRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    restore_run_id: str
    expected_database_records: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    expected_file_sha256: dict[str, dict[str, str]] = Field(default_factory=dict)


class RepairProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verification_run_id: str
    current_plan_yaml: str
    project_id: str


class RepairApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    approved_by: str


class RepairRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    approval: RepairApproval
    expected_database_records: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    expected_file_sha256: dict[str, dict[str, str]] = Field(default_factory=dict)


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
                "source_inventory": None,
                "inventory_comparison": None,
                "inventory_coverage": "not_performed",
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
        source_inventory = (
            build_source_inventory(plan, request.project_id, resolution.inventory)
            if resolution.inventory is not None else None
        )
        comparison = compare_source_inventory(source_inventory) if source_inventory else None
        inventory_complete = comparison is not None and not any((
            comparison.uncovered,
            comparison.unsupported,
            comparison.ambiguous,
        ))
        inventory_findings = []
        if source_inventory is not None:
            for source in source_inventory.sources:
                if source.disposition == "covered":
                    continue
                message = {
                    "uncovered": "Persistent source has no backup assignment.",
                    "unsupported": "Persistent source is unsupported for the current backup method.",
                    "ambiguous": "Persistent source has conflicting declarations or backup assignments.",
                }[source.disposition]
                inventory_findings.append({
                    "path": f"source_inventory.{source.source_id}",
                    "code": source.reason_code or f"source_{source.disposition}",
                    "message": message,
                })
        all_errors = [*source_findings, *inventory_findings]
        return {
            "valid": resolution.status == "declared" and inventory_complete,
            "validation_scope": "schema_and_compose",
            "schema_validation": "valid",
            "source_resolution": "compose_declared" if resolution.status == "declared" else "failed",
            "compose_source_resolution": resolution.as_dict(),
            "source_inventory": source_inventory.model_dump(mode="json") if source_inventory else None,
            "inventory_comparison": comparison.model_dump(mode="json") if comparison else None,
            "inventory_coverage": "complete" if inventory_complete else "incomplete",
            "backup_execution": "not_started",
            "execution_started": False,
            "plan": plan.model_dump(mode="json"),
            "errors": all_errors,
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
        "source_inventory": None,
        "inventory_comparison": None,
        "inventory_coverage": "not_performed",
        "backup_execution": "not_started",
        "execution_started": False,
        "plan": None,
        "errors": errors,
    }


@app.post("/api/backup-runs")
def create_backup_run(request: BackupRunRequest) -> dict[str, Any]:
    """Execute only a fully covered plan against a server-registered project."""
    try:
        plan = parse_backup_plan_yaml(request.yaml)
    except (ValidationError, yaml.YAMLError, ValueError, TypeError, UnicodeError):
        raise HTTPException(422, detail={"code": "plan_invalid", "message": "Backup plan is invalid."}) from None
    resolution = resolve_plan_sources(plan, request.project_id)
    if resolution.inventory is None or resolution.status != "declared":
        raise HTTPException(409, detail={"code": "source_resolution_failed", "message": "Compose source resolution failed."})
    inventory = build_source_inventory(plan, request.project_id, resolution.inventory)
    from app.plans.compose_inspector import PROJECT_REGISTRY
    try:
        result = run_backup(plan, request.project_id, inventory, request.expected_inventory_hash,
                            DockerBackupBackend(), PROJECT_REGISTRY)
    except Exception:  # noqa: BLE001 -- return a sanitized API error for unexpected run failures
        raise HTTPException(500, detail={"code": "run_record_failed", "message": "Backup run could not be recorded."}) from None
    return result


@app.post("/api/restore-runs")
def create_restore_run(request: RestoreRunRequest) -> dict[str, Any]:
    """Restore a server-recorded completed backup into an isolated clean room."""
    return run_restore(request.backup_run_id, DockerRestoreBackend())


@app.post("/api/verification-runs")
def create_verification_run(request: VerificationRunRequest) -> dict[str, Any]:
    """Deterministically compare supplied ground truth with server-retained restore evidence."""
    return run_verification(request.restore_run_id, request.expected_database_records,
                            request.expected_file_sha256)


@app.post("/api/demo/recovery-verification")
def recovery_verification_demo() -> dict[str, Any]:
    """Show a passing synthetic recovery and deterministic detection of a missing record."""
    return run_recovery_verification_demo()


@app.post("/api/repair-proposals")
def create_repair_proposal(request: RepairProposalRequest) -> dict[str, Any]:
    """Diagnose saved deterministic evidence and propose a schema-validated plan change."""
    try:
        return create_persisted_proposal(request.verification_run_id, request.current_plan_yaml,
                                         project_id=request.project_id)
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        raise HTTPException(409, detail={"code": "repair_proposal_unavailable",
                                         "message": "Verification evidence or proposed plan is not actionable."}) from None


@app.post("/api/repair-runs")
def create_repair_run(request: RepairRunRequest) -> dict[str, Any]:
    """Apply a validated repair only after an explicit approval decision."""
    try:
        return execute_approved_proposal(
            request.proposal_id, request.approval.decision, request.approval.approved_by,
            request.expected_database_records, request.expected_file_sha256,
        )
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        raise HTTPException(409, detail={"code": "repair_not_applied",
                                         "message": "Repair proposal is invalid, already used, or unavailable."}) from None


@app.post("/api/demo/recovery-loop")
def recovery_loop_demo() -> dict[str, Any]:
    """Run a synthetic diagnose, propose, explicitly approve and deterministically re-verify loop."""
    return run_synthetic_repair_demo()
