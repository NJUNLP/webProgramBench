"""Site-owned discovery and unchanged native copy contract (no Docker resources)."""
from contextlib import nullcontext
from pathlib import Path
import json
import sys
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
from workflows.testsuite import export
from wcs_recipe.assembly import assemble_experiment


def test_site_service_omitted_discovery():
    models = assemble_experiment(REPO / "experiments/testsuite/plane/adapt.yaml").projects

    class Workspace:
        def __init__(self, *args, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def operation(self, **kwargs):
            return nullcontext()
        def capture(self):
            return models

    # Only inventory capture is substituted; the native resolver is unmodified.
    with patch.object(export, "Workspace", Workspace), patch.object(export, "current_settings", return_value=None):
        assert export.export_service("experiment") == "website/api"


def test_collection_formats_native_json_after_copy(tmp_path):
    destination = tmp_path / "exports"
    destination.mkdir()
    payloads = {"endpoints.json": {"endpoints": [{"path": "/"}]},
                "schema.json": {"tables": [{"name": "users"}]}}
    for name, payload in payloads.items():
        (destination / name).write_text(json.dumps(payload))
    result = {"destination": str(destination), "service": "website/api"}
    with patch.object(export.copy_out, "fn", return_value=result) as copy:
        assert export.collect_inputs.fn(str(tmp_path), "website/api") == result
    copy.assert_called_once_with(str(tmp_path), "website/api", "/exports/.", "exports")
    for name, payload in payloads.items():
        assert (destination / name).read_text() == json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
