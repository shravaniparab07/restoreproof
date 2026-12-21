# Backup plan validation API

## `POST /api/backup-plans/validate`

This endpoint validates YAML structure using the same Pydantic schema as the plan parser. It does not inspect a Compose project, resolve service or volume availability, read credentials or source data, start containers, create backups, or execute shell commands.

### Request

```json
{
  "yaml": "version: 1\ndatabase:\n  service: postgres\n  database: restoreproof\n  method: logical_dump\n  credential_env: POSTGRES_PASSWORD\n  destination: database/restoreproof.dump\nfile_volumes:\n  - service: sample-app\n    mount_path: /app/data\n    destination: files/sample-app-data\n"
}
```

The YAML document limit is 65,536 UTF-8 bytes. Unknown request fields are rejected. The schema rejects duplicate mapping keys, unknown plan fields, unsupported versions/methods, invalid identifiers, unsafe paths, and colliding artifact destinations.

### Structurally valid response

```json
{
  "valid": true,
  "validation_scope": "schema_only",
  "source_resolution": "not_performed",
  "execution_started": false,
  "plan": {
    "version": 1,
    "database": {
      "service": "postgres",
      "database": "restoreproof",
      "method": "logical_dump",
      "credential_env": "POSTGRES_PASSWORD",
      "destination": "database/restoreproof.dump"
    },
    "file_volumes": [
      {
        "service": "sample-app",
        "mount_path": "/app/data",
        "destination": "files/sample-app-data"
      }
    ]
  },
  "errors": []
}
```

`valid: true` means only that the plan conforms to the schema. It does not mean any named service, database, or mount exists.

### Invalid plan response

Malformed YAML and schema failures return HTTP 200 with `valid: false`, `plan: null`, and one or more sanitized errors. Request-body shape errors return HTTP 422 with sanitized field errors and no submitted input values.

```json
{
  "valid": false,
  "validation_scope": "schema_only",
  "source_resolution": "not_performed",
  "execution_started": false,
  "plan": null,
  "errors": [
    {
      "path": "file_volumes.0.destination",
      "code": "value_error",
      "message": "Value error, must not contain empty, '.', or '..' path segments"
    }
  ]
}
```

Error messages do not include Pydantic input values or YAML source lines. YAML syntax errors may include a line/column location but never a source excerpt. The endpoint is validation-only; Compose-aware source resolution is a later capability.
