from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading

import pytest
pytest.importorskip("wcs_task", reason="Install the optional task extra")
from wcs_task import Task, TaskError
from wcs_cli import emit, load_settings
from wcs_resource_manager.ledger import ResourceError
from task_support import setup, target, cleanup
from workspace_support import cli

SCENE = Path(__file__).resolve().parent


@pytest.fixture
def context(tmp_path):
    recipe, settings = setup(SCENE, tmp_path)
    task = Task.initialize(tmp_path / "task")
    try:
        yield task, recipe, settings, tmp_path
    finally:
        cleanup(SCENE, tmp_path)


@pytest.mark.parametrize("interruption", ["published", "reserved", "before_up"])
def test_retry_published_and_reserved_context(context, monkeypatch, interruption):
    from wcs_resource_manager import compose_render
    from wcs_exp import operations
    task, recipe, settings, work = context
    directory = target(work, interruption)
    original = compose_render.render_compose
    def interrupted_render(*args, **kwargs):
        def checkpoint(phase):
            assert task.experiment("group") == directory
            if phase == interruption:
                raise KeyboardInterrupt("simulated worker exit")
        return original(*args, **kwargs, checkpoint=checkpoint)
    original_up = operations.up
    def interrupted_up(*args, **kwargs):
        assert task.experiment("group") == directory
        raise KeyboardInterrupt("simulated exit before up")
    with monkeypatch.context() as patch:
        if interruption == "before_up":
            patch.setattr(operations, "up", interrupted_up)
        else:
            patch.setattr(compose_render, "render_compose", interrupted_render)
        with pytest.raises(KeyboardInterrupt):
            task.prepare_experiment("group", recipe, destination=directory, settings=settings)
    assert task.experiment("group") == directory
    recipe.unlink()
    result = task.prepare_experiment("group", recipe, settings=settings)
    assert result["reused"] and result["directory"] == str(directory)
    assert result["projects"][0]["services"][0]["state"] == "running"


def test_same_group_prepared_once(context):
    task, recipe, settings, work = context
    directory = target(work, "same")
    barrier = threading.Barrier(2)
    def prepare(_):
        barrier.wait()
        return task.prepare_experiment("group", recipe, destination=directory, settings=settings)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(prepare, range(2)))
    assert sorted(item["reused"] for item in results) == [False, True]
    assert len({item["projects"][0]["services"][0]["container_id"] for item in results}) == 1


def test_bound_experiment_reuses_without_local_assembly_cache(context):
    task, recipe, settings, work = context
    directory = target(work, "external")
    first = task.prepare_experiment("original", recipe, destination=directory, settings=settings)
    other = Task.initialize(work / "another-task")
    other.bind_experiment("borrowed", directory, settings)
    recipe.unlink()
    result = other.prepare_experiment("borrowed", recipe, settings=settings)
    assert result["reused"]
    assert result["projects"][0]["services"][0]["container_id"] == first["projects"][0]["services"][0]["container_id"]
    assert not (other.directory / "assembled").exists()


def test_different_groups_reach_preparation_concurrently(context, monkeypatch):
    from wcs_recipe import assembly
    task, recipe, settings, work = context
    barrier = threading.Barrier(2, timeout=30)
    original = assembly.assemble_experiment
    def assemble(*args):
        barrier.wait()  # Fails if a Task-wide lock holds the other group out.
        return original(*args)
    monkeypatch.setattr(assembly, "assemble_experiment", assemble)
    directories = [target(work, name) for name in ("one", "two")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda i: task.prepare_experiment(str(i), recipe, destination=directories[i], settings=settings), range(2)))
    assert len({item["directory"] for item in results}) == 2


def test_unknown_target_is_not_overwritten(context):
    task, recipe, settings, work = context
    directory = target(work, "unknown")
    directory.mkdir(parents=True)
    (directory / "user-file").write_text("keep")
    with pytest.raises(ResourceError, match="choose a new directory"):
        task.prepare_experiment("group", recipe, destination=directory, settings=settings)
    assert (directory / "user-file").read_text() == "keep"


def test_prepare_events_are_visible_before_up(context, monkeypatch):
    from wcs_exp import operations
    import json
    import subprocess
    import sys
    import time
    task, recipe, settings, work = context
    directory = target(work, "stream")
    script = work / "held.py"
    script.write_text('''from pathlib import Path
import sys,time
from wcs_exp import operations
original=operations.up
def held(*args, **kwargs):
    Path("before-up").touch()
    while not Path("release-up").exists(): time.sleep(.05)
    return original(*args, **kwargs)
operations.up=held
from wcs_task.cli import main
raise SystemExit(main(sys.argv[1:]))
''')
    events, result = work / "stream.events.jsonl", work / "stream.json"
    with (work / "human.log").open("w") as log:
        process = subprocess.Popen([sys.executable, str(script), "experiment", "prepare", str(task.directory), "group", str(recipe), "-dest", str(directory), "-o", "human", "-o", f"json={result}", "-o", f"event={events}"], cwd=work, stdout=log, stderr=log)
        try:
            while not (work / "before-up").exists():
                assert process.poll() is None, (work / "human.log").read_text()
                time.sleep(.05)
            assert not result.exists()
            assert any(json.loads(row)["type"] == "wcs.command.progress" for row in events.read_text().splitlines())
        finally:
            (work / "release-up").touch()
            assert process.wait() == 0, (work / "human.log").read_text()
    final = json.loads(result.read_text())
    assert json.loads(events.read_text().splitlines()[-1])["data"]["result"] == final
