"""The existing command result envelope, shared by CLI and workflow adapters."""

from datetime import datetime, timezone


def document(command, status, data=None, *, errors=None, warnings=None):
    return {
        "schema_version": 2,
        "command": command,
        "status": status,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "data": data,
        "warnings": warnings or [],
        "errors": errors or [],
    }
