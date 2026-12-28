"""A minimal local consumer of the shared output library; no Docker activity."""

from datetime import datetime, timezone
from rich.table import Table

from wcs_cli import Parser, add_output_argument


def parser():
    result = Parser(prog="wcs-output-demo")
    add_output_argument(result)
    result.set_defaults(command_id="output")
    return result


def document(command, status, data=None, *, warnings=None, errors=None):
    return {
        "schema_version": 2, "command": command, "status": status,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "data": data, "warnings": warnings or [], "errors": errors or [],
    }


def human(result, console):
    console.print("[bold]Output routing demonstration[/bold]")
    console.print("Generated at: " + result["generated_at"])
    for error in result["errors"]:
        console.print(f"{error['code']}: {error['message']}", markup=False)
    if result["data"] is not None:
        console.print(result["data"]["message"], markup=False)
        table = Table("Resource")
        for kind in result["data"]["resources"]:
            table.add_row(kind)
        console.print(table)
