"""Focused regressions for the Vikunja export publication boundary.

These tests exercise the real ``export.sh`` and ``export-publish.py`` on the
host with stub route/schema/validation tools, plus the publication helper
directly.  They do not start containers or use the scene's network, ports or
Docker resources; the container-level export and the consumer
``docker cp /exports/.`` run belong to the scene test.

Contract under test:
  * publication exchanges the complete active *directory* with a staged
    directory in one ``renameat2(RENAME_EXCHANGE)`` syscall;
  * there is no multi-step fallback: an unsupported or failing exchange fails
    closed and leaves both directories unchanged;
  * a failure midway through staging or immediately before the commit leaves
    the previous package byte-identical;
  * a failure immediately after the exchange exposes the complete new batch;
  * SIGKILL before the exchange keeps the old package, after the exchange
    leaves the complete new package;
  * the superseded batch is retained, not deleted, and its log is not mutated;
  * ``/exports`` is a permanent symlink to the real ``current`` directory, so
    the consumer's ``docker cp /exports/.`` copies flat regular files;
  * the summary hashes come from the final resolved directory.
"""

import errno
import hashlib
import importlib.util
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
WEBSITE = REPO / "docker" / "websites" / "vikunja"
EXPORT_SCRIPT = WEBSITE / "scripts" / "export.sh"
PUBLISH_SCRIPT = WEBSITE / "scripts" / "export-publish.py"
DOCKERFILE = WEBSITE / "Dockerfile"
COMPOSE = WEBSITE / "compose.yaml"

EXPORT_FILES = (
    "endpoints.json",
    "endpoints.raw.json",
    "native-coverage.json",
    "schema.json",
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
    "routes.native.json",
    "openapi.native.json",
    "swagger.native.json",
    "native-generation.log",
)
INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
OLD = b"old-batch:"


# ---------------------------------------------------------------------------
# Host-only harness for export.sh
# ---------------------------------------------------------------------------


def _write(path, content, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)


def _make_workspace(tmp_path):
    root = tmp_path / "run"
    input_dir = root / "input"
    tools = root / "tools"
    bin_dir = root / "bin"
    exports = root / "exports"
    stage_root = root / "stage-root"
    work = root / "work"
    for directory in (input_dir, tools, bin_dir, exports, stage_root, work):
        directory.mkdir(parents=True)

    for name in INITIAL_FILES:
        _write(input_dir / name, '{"seed": "%s"}\n' % name)
    _write(root / "endpoint-exclusions.json", "[]\n")

    # Stub native route exporter: writes the --native document and a contract
    # document on stdout (captured by export.sh).
    _write(
        bin_dir / "routes-export",
        "#!/bin/sh\n"
        'native=""\n'
        'while [ "$#" -gt 0 ]; do\n'
        '  case "$1" in --native) native="$2"; shift 2 ;; *) shift ;; esac\n'
        "done\n"
        'printf \'{"routes": []}\\n\' > "$native"\n'
        'printf \'{"registry": true}\\n\'\n',
        0o755,
    )
    # Stub curl: honour -o so the live document fetches stay deterministic.
    _write(
        bin_dir / "curl",
        "#!/bin/sh\n"
        'out=""\n'
        'previous=""\n'
        'for argument in "$@"; do\n'
        '  [ "$previous" = "-o" ] && out="$argument"\n'
        '  previous="$argument"\n'
        "done\n"
        '[ -n "$out" ] && printf \'{"stub": true}\\n\' > "$out"\n'
        "exit 0\n",
        0o755,
    )
    _write(
        tools / "filter.py",
        "import sys\n"
        "sys.stdin.buffer.read()\n"
        'print(\'{"endpoints": [{"path": "/api/v2/health", "methods": ["GET"]}]}\')\n',
    )
    _write(
        tools / "schema.sh",
        "#!/bin/sh\n"
        'printf \'{"tables": []}\\n\'\n',
        0o755,
    )
    _write(
        tools / "reconcile.py",
        "import argparse, json\n"
        "parser = argparse.ArgumentParser()\n"
        "parser.add_argument('--registry')\n"
        "parser.add_argument('--openapi')\n"
        "parser.add_argument('--swagger')\n"
        "parser.add_argument('--endpoints-output', required=True)\n"
        "parser.add_argument('--coverage-output', required=True)\n"
        "parser.add_argument('--website')\n"
        "args = parser.parse_args()\n"
        "raw = {'endpoints': [{'path': '/api/v2/health', 'methods': ['GET']}]}\n"
        "open(args.endpoints_output, 'w').write(json.dumps(raw) + '\\n')\n"
        "open(args.coverage_output, 'w').write('{\"coverage\": true}\\n')\n",
    )
    _write(
        tools / "validate.py",
        "import argparse\n"
        "parser = argparse.ArgumentParser()\n"
        "parser.add_argument('--work-dir', required=True)\n"
        "parser.add_argument('--input-dir')\n"
        "parser.add_argument('--exclusions')\n"
        "parser.add_argument('--website')\n"
        "parser.parse_args()\n",
    )

    # The previous validated package.
    for name in EXPORT_FILES:
        _write(exports / name, (OLD + name.encode() + b"\n").decode(), 0o644)
    exports.chmod(0o755)

    environment = os.environ.copy()
    environment.update(
        {
            "PATH": str(bin_dir) + os.pathsep + environment["PATH"],
            "TMPDIR": str(work),
            "WCS_EXPORT_ROOT": str(exports),
            "WCS_EXPORT_STAGE_ROOT": str(stage_root),
            "WCS_EXPORT_INPUT_DIR": str(input_dir),
            "WCS_VIKUNJA_ROUTES_EXPORT": str(bin_dir / "routes-export"),
            "WCS_ENDPOINT_TOOLS": str(tools),
            "WCS_ENDPOINT_EXCLUSIONS": str(root / "endpoint-exclusions.json"),
            "WCS_RECONCILE_SCRIPT": str(tools / "reconcile.py"),
            "WCS_VALIDATE_SCRIPT": str(tools / "validate.py"),
            "WCS_EXPORT_PUBLISH_SCRIPT": str(PUBLISH_SCRIPT),
            "WCS_EXPORT_BASE_URL": "http://127.0.0.1:1",
            "WCS_WEBSITE_ID": "vikunja",
        }
    )
    for variable in (
        "WCS_EXPORT_FAIL_AFTER_ROUTES",
        "WCS_EXPORT_FAIL_DURING_STAGING",
        "WCS_EXPORT_FAIL_BEFORE_COMMIT",
        "WCS_EXPORT_FAIL_BEFORE_DELIVERY",
        "WCS_EXPORT_FAIL_AFTER_COMMIT",
        "WCS_EXPORT_PAUSE_BEFORE_COMMIT",
        "WCS_EXPORT_PAUSE_AFTER_COMMIT",
        "WCS_KEEP_EXPORT_STAGING",
    ):
        environment.pop(variable, None)
    return {
        "root": root,
        "input": input_dir,
        "exports": exports,
        "stage_root": stage_root,
        "env": environment,
    }


def _snapshot(directory):
    result = {}
    for path in sorted(Path(directory).iterdir()):
        assert path.is_file() and not path.is_symlink(), path
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        result[path.name] = digest
    return result


def _stage_leftovers(workspace):
    return sorted(
        path.name
        for path in workspace["stage_root"].iterdir()
        if path.name != ".publish.lock"
    )


def _retired(workspace):
    return [
        workspace["stage_root"] / name
        for name in _stage_leftovers(workspace)
        if name.startswith("retired.")
    ]


def _run_export(workspace, extra_env=None, timeout=60):
    environment = workspace["env"].copy()
    environment.update(extra_env or {})
    return subprocess.run(
        ["sh", str(EXPORT_SCRIPT)],
        env=environment,
        cwd=str(workspace["root"]),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _names(directory):
    return {path.name for path in Path(directory).iterdir()}


def _assert_flat_regular_files(directory):
    resolved = Path(directory).resolve()
    assert resolved.is_dir()
    assert _names(resolved) == set(EXPORT_FILES)
    for name in EXPORT_FILES:
        path = resolved / name
        assert stat.S_ISREG(path.lstat().st_mode), path
        assert not path.is_symlink(), path
    assert not any(path.is_dir() for path in resolved.iterdir())


# ---------------------------------------------------------------------------
# Whole-batch publication
# ---------------------------------------------------------------------------


def test_whole_directory_publication_is_atomic_and_flat(tmp_path):
    workspace = _make_workspace(tmp_path)
    previous = _snapshot(workspace["exports"])

    completed = _run_export(workspace)

    assert completed.returncode == 0, completed.stderr
    summary = json.loads(completed.stdout)
    assert summary["export_root"] == str(workspace["exports"])
    assert summary["publication"] == {"method": "exchange", "atomic": True}
    assert set(summary["files"]) == set(EXPORT_FILES)
    assert summary["resolved_export_root"] == os.path.realpath(workspace["exports"])

    _assert_flat_regular_files(workspace["exports"])
    current = _snapshot(workspace["exports"])
    assert current != previous
    for name in EXPORT_FILES:
        assert OLD not in (workspace["exports"] / name).read_bytes(), name
    for name in INITIAL_FILES:
        assert (workspace["exports"] / name).read_bytes() == (
            workspace["input"] / name
        ).read_bytes()

    # The summary describes the final stable files.
    for name, metadata in summary["files"].items():
        content = (workspace["exports"] / name).read_bytes()
        assert hashlib.sha256(content).hexdigest() == metadata["sha256"]
        assert len(content) == metadata["bytes"]

    # The superseded package is retained, not deleted, and its log is intact.
    retired = _retired(workspace)
    assert len(retired) == 1
    assert summary["superseded_batch"] == str(retired[0])
    assert _snapshot(retired[0]) == previous
    assert (retired[0] / "native-generation.log").read_bytes() == (
        OLD + b"native-generation.log\n"
    )


def test_public_root_symlink_resolves_to_real_current_directory(tmp_path):
    workspace = _make_workspace(tmp_path)
    state = workspace["root"] / "state"
    state.mkdir()
    shutil.rmtree(workspace["exports"])
    public = workspace["exports"]
    public.symlink_to(state / "current", target_is_directory=True)
    workspace["env"]["WCS_EXPORT_ROOT"] = str(public)
    workspace["env"]["WCS_EXPORT_STAGE_ROOT"] = str(state)
    link_inode = os.lstat(public).st_ino

    completed = _run_export(workspace)

    assert completed.returncode == 0, completed.stderr
    summary = json.loads(completed.stdout)
    assert summary["export_root"] == str(public)
    assert summary["resolved_export_root"] == str(state / "current")
    # The permanent symlink never changes; only its real target was exchanged.
    assert public.is_symlink()
    assert os.lstat(public).st_ino == link_inode
    assert os.readlink(public) == str(state / "current")
    assert (state / "current").is_dir() and not (state / "current").is_symlink()
    _assert_flat_regular_files(public)


def test_first_publication_creates_missing_active_directory(tmp_path):
    workspace = _make_workspace(tmp_path)
    state = workspace["root"] / "state"
    state.mkdir()
    shutil.rmtree(workspace["exports"])
    public = workspace["exports"]
    public.symlink_to(state / "current", target_is_directory=True)
    workspace["env"]["WCS_EXPORT_ROOT"] = str(public)
    workspace["env"]["WCS_EXPORT_STAGE_ROOT"] = str(state)
    assert not (state / "current").exists()

    completed = _run_export(workspace)

    assert completed.returncode == 0, completed.stderr
    _assert_flat_regular_files(public)
    assert (state / "current").is_dir() and not (state / "current").is_symlink()


def test_non_directory_export_root_is_refused(tmp_path):
    workspace = _make_workspace(tmp_path)
    shutil.rmtree(workspace["exports"])
    workspace["exports"].write_text("not a directory", encoding="utf-8")

    completed = _run_export(workspace)

    assert completed.returncode != 0
    assert "not a directory" in completed.stderr
    assert workspace["exports"].read_text(encoding="utf-8") == "not a directory"


@pytest.mark.parametrize(
    "variable",
    [
        "WCS_EXPORT_FAIL_AFTER_ROUTES",
        "WCS_EXPORT_FAIL_DURING_STAGING",
        "WCS_EXPORT_FAIL_BEFORE_COMMIT",
        "WCS_EXPORT_FAIL_BEFORE_DELIVERY",
    ],
)
def test_precommit_failure_leaves_previous_bundle_immutable(tmp_path, variable):
    workspace = _make_workspace(tmp_path)
    previous = _snapshot(workspace["exports"])

    completed = _run_export(workspace, {variable: "1"})

    assert completed.returncode != 0, completed.stdout
    assert _snapshot(workspace["exports"]) == previous
    assert _names(workspace["exports"]) == set(EXPORT_FILES)
    assert completed.stdout == ""
    assert _retired(workspace) == []
    assert _stage_leftovers(workspace) == []


def test_failure_at_commit_boundary_exposes_complete_new_batch(tmp_path):
    workspace = _make_workspace(tmp_path)
    previous = _snapshot(workspace["exports"])

    completed = _run_export(workspace, {"WCS_EXPORT_FAIL_AFTER_COMMIT": "1"})

    # The run reports failure, but the atomic boundary has already passed: the
    # active package is entirely new, never a mixture of old and new files.
    assert completed.returncode != 0
    assert completed.stdout == ""
    _assert_flat_regular_files(workspace["exports"])
    current = _snapshot(workspace["exports"])
    assert current != previous
    for name in EXPORT_FILES:
        assert OLD not in (workspace["exports"] / name).read_bytes(), name
    retired = _retired(workspace)
    assert len(retired) == 1
    assert _snapshot(retired[0]) == previous


# ---------------------------------------------------------------------------
# Interruption around the commit boundary
# ---------------------------------------------------------------------------


def _spawn_paused_export(workspace, variable, seconds=60):
    environment = workspace["env"].copy()
    environment[variable] = str(seconds)
    stdout_path = workspace["root"] / (variable + ".stdout")
    stderr_path = workspace["root"] / (variable + ".stderr")
    stdout_handle = stdout_path.open("w")
    stderr_handle = stderr_path.open("w")
    process = subprocess.Popen(
        ["sh", str(EXPORT_SCRIPT)],
        env=environment,
        cwd=str(workspace["root"]),
        stdout=stdout_handle,
        stderr=stderr_handle,
        start_new_session=True,
        text=True,
    )
    return process, stdout_handle, stderr_handle, stderr_path


def _wait_for(process, stderr_path, marker, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if stderr_path.exists() and marker in stderr_path.read_text(
            encoding="utf-8", errors="replace"
        ):
            return
        if process.poll() is not None:
            raise AssertionError(
                "export exited before %r: %s"
                % (marker, stderr_path.read_text(encoding="utf-8", errors="replace"))
            )
        time.sleep(0.05)
    raise AssertionError("timed out waiting for %r" % marker)


def _kill_group(process):
    os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    process.wait(timeout=10)


@pytest.mark.parametrize(
    "variable,marker,expect_old",
    [
        (
            "WCS_EXPORT_PAUSE_BEFORE_COMMIT",
            "pausing before publication commit",
            True,
        ),
        (
            "WCS_EXPORT_PAUSE_AFTER_COMMIT",
            "pausing after publication commit",
            False,
        ),
    ],
)
def test_sigkill_at_commit_boundary_is_all_or_nothing(
    tmp_path, variable, marker, expect_old
):
    workspace = _make_workspace(tmp_path)
    previous = _snapshot(workspace["exports"])

    process, stdout_handle, stderr_handle, stderr_path = _spawn_paused_export(
        workspace, variable
    )
    try:
        _wait_for(process, stderr_path, marker)
        _kill_group(process)
    finally:
        stdout_handle.close()
        stderr_handle.close()

    _assert_flat_regular_files(workspace["exports"])
    current = _snapshot(workspace["exports"])
    if expect_old:
        assert current == previous
        assert _retired(workspace) == []
    else:
        assert current != previous
        for name in EXPORT_FILES:
            assert OLD not in (workspace["exports"] / name).read_bytes(), name
        retired = _retired(workspace)
        assert len(retired) == 1
        assert _snapshot(retired[0]) == previous


# ---------------------------------------------------------------------------
# Publication helper: atomic only, fail closed, never deletes
# ---------------------------------------------------------------------------


def _load_publisher():
    spec = importlib.util.spec_from_file_location("vikunja_export_publish", PUBLISH_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_pair(tmp_path):
    current = tmp_path / "state" / "current"
    stage = tmp_path / "state" / "batch.test"
    current.mkdir(parents=True)
    stage.mkdir(parents=True)
    for name in EXPORT_FILES:
        (current / name).write_text("old-" + name, encoding="utf-8")
        (stage / name).write_text("new-" + name, encoding="utf-8")
    return current, stage


def test_helper_exchanges_complete_directories_and_retains_old(tmp_path):
    module = _load_publisher()
    current, stage = _make_pair(tmp_path)
    previous = _snapshot(current)

    summary = module.publish(str(stage), str(current))

    assert summary == {"method": "exchange", "atomic": True}
    assert _names(current) == set(EXPORT_FILES)
    for name in EXPORT_FILES:
        assert (current / name).read_text(encoding="utf-8") == "new-" + name
    # The superseded package remains at the staging path, untouched.
    assert _snapshot(stage) == previous


def test_unsupported_exchange_fails_closed_without_fallback(tmp_path, monkeypatch):
    module = _load_publisher()
    current, stage = _make_pair(tmp_path)
    previous = _snapshot(current)
    stage_before = _snapshot(stage)

    def unsupported(path_a, path_b):
        raise module.PublishError(
            "libc does not provide renameat2; refusing a non-atomic publication"
        )

    monkeypatch.setattr(module, "rename_exchange", unsupported)
    with pytest.raises(module.PublishError):
        module.publish(str(stage), str(current))

    assert _snapshot(current) == previous
    assert _snapshot(stage) == stage_before
    assert not (tmp_path / "state" / ("current.previous.%d" % os.getpid())).exists()


def test_exchange_error_fails_closed(tmp_path, monkeypatch):
    module = _load_publisher()
    current, stage = _make_pair(tmp_path)
    previous = _snapshot(current)
    stage_before = _snapshot(stage)

    def failing_exchange(path_a, path_b):
        raise module.PublishError(
            "renameat2(RENAME_EXCHANGE) failed: %s" % errno.EIO
        )

    monkeypatch.setattr(module, "rename_exchange", failing_exchange)
    with pytest.raises(module.PublishError):
        module.publish(str(stage), str(current))

    assert _snapshot(current) == previous
    assert _snapshot(stage) == stage_before


def test_helper_rejects_symlinked_directories(tmp_path):
    module = _load_publisher()
    current, stage = _make_pair(tmp_path)
    link = tmp_path / "linked-current"
    link.symlink_to(current, target_is_directory=True)

    with pytest.raises(module.PublishError, match="not a real directory"):
        module.publish(str(stage), str(link))


# ---------------------------------------------------------------------------
# Image / composition contract
# ---------------------------------------------------------------------------


def test_image_and_compose_declare_publication_contract():
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    assert "ln -s /var/lib/wcs-exports/current /exports" in dockerfile
    assert "/var/lib/wcs-exports" in dockerfile
    assert "export-publish.py" in dockerfile
    # No privilege escalation and no multi-step publication helper.
    assert "4755" not in dockerfile
    assert "wcs-export-publish" not in dockerfile
    assert "export-publish.c" not in dockerfile

    compose = COMPOSE.read_text(encoding="utf-8")
    assert 'io.webclonesuite.export-inputs: "true"' in compose
