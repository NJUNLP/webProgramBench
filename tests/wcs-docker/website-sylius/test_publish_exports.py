"""Focused publication-boundary tests for the Sylius in-container exporter.

These tests exercise the real filesystem commit used by
``docker/websites/sylius/scripts/publish-exports.py``. No Docker, image or
network resource is required. The guarantees under test are:

* a successful existing-directory publication is one ``renameat2`` exchange;
* an unavailable/failed exchange fails closed and preserves every old byte
  (there is no two-rename fallback);
* a SIGKILL immediately before the commit leaves the complete old bundle;
* a SIGKILL immediately after the commit leaves the complete new bundle.

The pre-commit pause proves failure before publication. The post-commit pause
is the only deterministic way to kill in the window right after the atomic
commit without faking the exchange.
"""

from __future__ import annotations

import errno
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
MODULE_PATH = REPO / "docker/websites/sylius/scripts/publish-exports.py"
FIVE_PIECE = (
    "endpoints.json",
    "schema.json",
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)

CHILD = r"""
import importlib.util, sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("publish_exports_under_test", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.publish(Path(sys.argv[2]), Path(sys.argv[3]), "sylius", {"native_endpoints": 1})
"""


def load_module():
    spec = importlib.util.spec_from_file_location(
        "publish_exports_under_test", MODULE_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def snapshot(root: Path) -> dict[str, object]:
    """Every entry below root, distinguishing files, dirs and symlinks."""
    result: dict[str, object] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ("symlink", os.readlink(path))
        elif path.is_dir():
            result[relative] = ("dir",)
        else:
            result[relative] = ("file", path.read_bytes())
    return result


def seed_bundle(root: Path, tag: str) -> None:
    root.mkdir()
    for name in FIVE_PIECE:
        (root / name).write_bytes(f"{tag}:{name}".encode())
    (root / "notes").mkdir()
    (root / "notes/readme.txt").write_bytes(f"{tag}:unrelated nested".encode())
    (root / "empty").write_bytes(b"")


def new_staging(root: Path) -> None:
    root.mkdir()
    for name in FIVE_PIECE:
        (root / name).write_bytes(f"new:{name}".encode())
    (root / "fresh.txt").write_bytes(b"new:extra")


def wait_for(path: Path, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.02)
    raise AssertionError(f"published test child never wrote {path}")


def spawn(module, staging: Path, target: Path, **environment):
    env = dict(os.environ, **environment)
    return subprocess.Popen(
        [sys.executable, "-c", CHILD, str(MODULE_PATH), str(staging), str(target)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def test_actual_renameat2_exchange_swaps_both_directories(tmp_path):
    module = load_module()
    old = tmp_path / "old"
    new = tmp_path / "new"
    seed_bundle(old, "old")
    new_staging(new)
    old_before = snapshot(old)
    new_before = snapshot(new)

    exchanged, detail = module.exchange(new, old)

    assert exchanged, detail
    assert detail == "renameat2-RENAME_EXCHANGE"
    assert snapshot(old) == new_before
    assert snapshot(new) == old_before


def test_successful_first_publication_includes_staged_report(tmp_path):
    module = load_module()
    target = tmp_path / "exports"
    staging = tmp_path / "exports.staging.1"
    new_staging(staging)

    method = module.publish(staging, target, "sylius", {"native_endpoints": 7})

    assert method == "rename-into-missing-target"
    assert not staging.exists()
    report = json.loads((target / ".wcs-publish-report.json").read_text())
    assert report["method"] == method
    assert report["native_endpoints"] == 7
    for name in FIVE_PIECE:
        assert (target / name).read_bytes() == f"new:{name}".encode()
        assert report["files"][name]["sha256"] == module.sha256(target / name)
        assert report["files"][name]["bytes"] == (target / name).stat().st_size


def test_successful_exchange_replaces_old_bundle_atomically(tmp_path):
    module = load_module()
    target = tmp_path / "exports"
    staging = tmp_path / "exports.staging.2"
    seed_bundle(target, "old")
    new_staging(staging)

    method = module.publish(staging, target, "sylius", {"native_endpoints": 8})

    assert method == "renameat2-RENAME_EXCHANGE"
    assert not staging.exists()
    assert (target / "fresh.txt").read_bytes() == b"new:extra"
    assert not (target / "notes").exists()
    report = json.loads((target / ".wcs-publish-report.json").read_text())
    assert report["method"] == "renameat2-RENAME_EXCHANGE"


@pytest.mark.parametrize(
    "failure",
    [
        (False, "renameat2-not-exported"),
        (False, "renameat2-failed-EOPNOTSUPP"),
    ],
)
def test_unsupported_exchange_preserves_every_old_byte(tmp_path, failure):
    module = load_module()
    target = tmp_path / "exports"
    staging = tmp_path / "exports.staging.3"
    seed_bundle(target, "old")
    new_staging(staging)
    before = snapshot(target)

    with patch.object(module, "exchange", return_value=failure):
        with pytest.raises(OSError) as error:
            module.publish(staging, target, "sylius", {"native_endpoints": 9})

    assert error.value.errno == errno.ENOTSUP
    assert snapshot(target) == before
    # No two-rename fallback, backup, or partially published file.
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "exports",
        "exports.staging.3",
    ]
    for name in FIVE_PIECE:
        assert (staging / name).read_bytes() == f"new:{name}".encode()


def test_exchange_oserror_preserves_every_old_byte(tmp_path):
    module = load_module()
    target = tmp_path / "exports"
    staging = tmp_path / "exports.staging.4"
    seed_bundle(target, "old")
    new_staging(staging)
    before = snapshot(target)

    with patch.object(
        module, "exchange", side_effect=OSError(errno.EIO, "exchange failed")
    ):
        with pytest.raises(OSError):
            module.publish(staging, target, "sylius", {"native_endpoints": 10})

    assert snapshot(target) == before
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "exports",
        "exports.staging.4",
    ]


def test_report_staging_failure_aborts_before_commit(tmp_path):
    module = load_module()
    target = tmp_path / "exports"
    staging = tmp_path / "exports.staging.5"
    seed_bundle(target, "old")
    new_staging(staging)
    before = snapshot(target)

    with patch.object(
        module, "stage_report", side_effect=OSError(errno.ENOSPC, "disk full")
    ):
        with pytest.raises(OSError):
            module.publish(staging, target, "sylius", {"native_endpoints": 11})

    assert snapshot(target) == before
    assert (staging / "endpoints.json").read_bytes() == b"new:endpoints.json"


def test_sigkill_before_commit_leaves_complete_old_bundle(tmp_path):
    module = load_module()  # noqa: F841 - repository import check
    target = tmp_path / "exports"
    staging = tmp_path / "exports.staging.6"
    seed_bundle(target, "old")
    new_staging(staging)
    before = snapshot(target)

    process = spawn(
        module, staging, target, WCS_EXPORT_PAUSE_BEFORE_PUBLISH="1"
    )
    try:
        wait_for(tmp_path / "exports.paused")
        assert snapshot(target) == before
        process.send_signal(signal.SIGKILL)
        process.wait(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()

    assert process.returncode == -signal.SIGKILL
    assert snapshot(target) == before
    assert (staging / "endpoints.json").read_bytes() == b"new:endpoints.json"


def test_sigkill_after_commit_leaves_complete_new_bundle(tmp_path):
    module = load_module()  # noqa: F841 - repository import check
    target = tmp_path / "exports"
    staging = tmp_path / "exports.staging.7"
    seed_bundle(target, "old")
    new_staging(staging)
    old = snapshot(target)

    process = spawn(
        module, staging, target, WCS_EXPORT_PAUSE_AFTER_COMMIT="1"
    )
    try:
        wait_for(tmp_path / "exports.committed")
        # The marker is written only after the atomic exchange returned.
        assert (target / "endpoints.json").read_bytes() == b"new:endpoints.json"
        assert not (target / "notes").exists()
        # The old bundle is still at the staging path until cleanup.
        assert snapshot(staging) == old
        process.send_signal(signal.SIGKILL)
        process.wait(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()

    assert process.returncode == -signal.SIGKILL
    assert (target / "endpoints.json").read_bytes() == b"new:endpoints.json"
    assert not (target / "notes").exists()
    report = json.loads((target / ".wcs-publish-report.json").read_text())
    for name in FIVE_PIECE:
        assert report["files"][name]["sha256"] == module.sha256(target / name)
    assert snapshot(staging) == old


@pytest.mark.parametrize("kind", ["file", "symlink", "dangling-symlink"])
def test_rejects_non_directory_exports_root_without_touching_it(tmp_path, kind):
    module = load_module()
    target = tmp_path / "exports"
    staging = tmp_path / "exports.staging.8"
    new_staging(staging)
    if kind == "file":
        target.write_bytes(b"not a directory")
    else:
        pointed = tmp_path / "pointed"
        if kind == "symlink":
            pointed.mkdir()
            (pointed / "keep").write_bytes(b"keep")
        target.symlink_to(pointed)
    before = snapshot(tmp_path) if kind == "file" else os.readlink(target)

    with pytest.raises(OSError):
        module.publish(staging, target, "sylius", {"native_endpoints": 12})

    if kind == "file":
        assert target.read_bytes() == b"not a directory"
    else:
        assert target.is_symlink()
        assert os.readlink(target) == before
        if kind == "symlink":
            assert (tmp_path / "pointed" / "keep").read_bytes() == b"keep"
    assert (staging / "endpoints.json").read_bytes() == b"new:endpoints.json"
