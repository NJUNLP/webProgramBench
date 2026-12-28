"""The worker-CLI checker accepts baseline direct host-copy result events.

Synthetic paths only: these tests do not assert host failure atomicity.
"""
from pathlib import Path
import sys

import pytest

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE))
from workflow_check import _published_destination


def test_completed_direct_copy_resolves_to_host_root(tmp_path):
    host = tmp_path / "exports"
    host.mkdir()
    assert _published_destination(tmp_path, {"destination": str(host)}) == host


@pytest.mark.parametrize("path", [".exports-abc/bundle", "other", "nested/exports"])
def test_rejects_non_host_copy_destination(tmp_path, path):
    (tmp_path / "exports").mkdir()
    with pytest.raises(AssertionError, match="target host exports"):
        _published_destination(tmp_path, {"destination": str(tmp_path / path)})


def test_rejects_missing_host_directory(tmp_path):
    with pytest.raises(AssertionError, match="not a real directory"):
        _published_destination(tmp_path, {"destination": str(tmp_path / "exports")})


def test_rejects_symlink_host_directory(tmp_path):
    (tmp_path / "other").mkdir()
    (tmp_path / "exports").symlink_to(tmp_path / "other", target_is_directory=True)
    with pytest.raises(AssertionError, match="not a real directory"):
        _published_destination(tmp_path, {"destination": str(tmp_path / "exports")})
