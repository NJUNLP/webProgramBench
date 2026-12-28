"""In-process adapters must preserve the strict CLI error-envelope contract."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from wcs_cli import Settings, SettingsError, UsageError
from wcs_cli.invocation import invoke
from wcs_resource_manager.cli import _envelope


@pytest.mark.parametrize(
    "failure,expected_code,expected_error",
    [
        (UsageError("invalid arguments"), 2, "usage_error"),
        (SettingsError("missing resource settings"), 1, "settings_invalid"),
        (RuntimeError("read_batch failed"), 1, "operation_failed"),
    ],
)
def test_inprocess_errors_supply_null_data_to_strict_envelopes(
    failure, expected_code, expected_error
):
    events = []
    args = SimpleNamespace(command_id="compose.render")

    def execute(args):
        raise failure

    result, code = invoke(
        args,
        execute=execute,
        document=_envelope,
        settings=Settings(Path("/unused"), {}),
        source="urn:wcs:test:compose.render",
        observer=events.append,
    )

    assert code == expected_code
    assert result["command"] == "compose.render"
    assert result["status"] == "error"
    assert result["data"] is None
    assert result["errors"] == [{"code": expected_error, "message": str(failure)}]
    assert events[-1]["type"] == "wcs.command.finished"
    assert events[-1]["data"] == {"exit_code": expected_code, "result": result}
