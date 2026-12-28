"""Keep each scenario's generated fixtures and temporary files in its workspace."""

import re
import tempfile
import uuid
from pathlib import Path

import pytest


def pytest_ignore_collect(collection_path, config):
    """Skip generated scene artifacts, retaining the wcs-cli/output feature."""
    try:
        parts = collection_path.relative_to(Path(__file__).parent).parts
    except ValueError:
        return None
    if len(parts) >= 3 and parts[2] in {"output", "preserved"}:
        return True
    return None


@pytest.fixture
def tmp_path(request):
    scenario = Path(request.node.path).parent
    name = re.sub(r"[^a-z0-9_-]", "-", request.node.name.lower())[:70]
    path = scenario / "output" / "unit" / f"{name}-{uuid.uuid4().hex[:8]}"
    path.mkdir(parents=True)
    return path


@pytest.fixture(autouse=True)
def scenario_temporary_directory(tmp_path, monkeypatch):
    # tempfile caches the selected directory, so set both it and TMPDIR.
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
