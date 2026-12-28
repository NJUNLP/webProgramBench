from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
from uuid import uuid4

import pytest
pytest.importorskip("wcs_task", reason="Install the optional task extra")
from wcs_task import Task, TaskError

SCENE = Path(__file__).resolve().parent


@pytest.fixture
def directory():
    path = SCENE / "output" / ("unit-" + uuid4().hex)
    path.mkdir(parents=True)
    try:
        yield path
    finally:
        shutil.rmtree(path)


def test_init_preserves_business_files_and_repeated_init(directory):
    (directory / "input").write_text("keep")
    task = Task.initialize(directory)
    task._associate("group", directory / "elsewhere")
    before = task.path.read_bytes(), task.path.stat().st_mtime_ns
    assert Task.initialize(directory).experiment("group") == directory / "elsewhere"
    assert (task.path.read_bytes(), task.path.stat().st_mtime_ns) == before
    assert (directory / "input").read_text() == "keep"


def test_missing_read_has_no_side_effect(directory):
    with pytest.raises(TaskError):
        Task.open(directory / "missing")
    assert not (directory / "missing").exists()
    with pytest.raises(TaskError, match="no experiment association"):
        Task.initialize(directory).experiment("unknown")


@pytest.mark.parametrize("content", ["{}", "experiments: []", "experiments: {group: relative}", "experiments: {group: 7}", "experiments: {a: /one, a: /two}", "!!python/object:bad {}"])
def test_invalid_manifest_is_not_overwritten(directory, content):
    (directory / "task.yaml").write_text(content)
    with pytest.raises(Exception):
        Task.initialize(directory)
    assert (directory / "task.yaml").read_text() == content


def test_failed_atomic_replace_preserves_old_document(directory, monkeypatch):
    import wcs_task.context as context
    task = Task.initialize(directory)
    original = task.path.read_bytes()
    def interrupted(*args):
        raise OSError("simulated interruption before publication")
    monkeypatch.setattr(context.os, "replace", interrupted)
    with pytest.raises(OSError, match="simulated interruption"):
        task._associate("group", directory / "experiment")
    assert task.path.read_bytes() == original
    assert not list(directory.glob(".task-*.tmp"))


def test_independent_updates_do_not_lose_associations(directory):
    task = Task.initialize(directory)
    with ThreadPoolExecutor(max_workers=10) as executor:
        list(executor.map(lambda index: task._associate(str(index), directory / str(index)), range(30)))
    assert len(Task.open(directory).describe()["experiments"]) == 30


def test_offline_read_has_no_runtime_imports(directory):
    import subprocess
    import sys
    Task.initialize(directory)
    script = """import sys
from wcs_task import Task
assert not any(name in sys.modules for name in ('docker', 'prefect', 'wcs_exp.workflow'))
print(Task.open(sys.argv[1]).describe())
"""
    subprocess.run([sys.executable, "-c", script, str(directory)], check=True)


def test_cli_conflict_keeps_standard_result_contract(directory, monkeypatch, capsys):
    import json
    from wcs_task.cli import main
    from wcs_resource_manager.ledger import ResourceError
    task = Task.initialize(directory / "task")
    def conflict(*args, **kwargs):
        raise ResourceError("resource_conflict", "existing resources overlap",
                            data={"conflicts": [{"resource": "subnet"}]}, conflict=True)
    monkeypatch.setattr(Task, "prepare_experiment", conflict)
    result = directory / "result.json"
    events = directory / "events.jsonl"
    code = main(["experiment", "prepare", str(task.directory), "group", "recipe.yaml",
                 "-o", "human", "-o", f"json={result}", "-o", f"event={events}"])
    payload = json.loads(result.read_text())
    assert code == 3 and payload["status"] == "conflict"
    assert not payload["errors"] and payload["warnings"][0]["code"] == "resource_conflict"
    assert json.loads(events.read_text().splitlines()[-1])["data"]["result"] == payload
    assert "resource_conflict" in capsys.readouterr().out
