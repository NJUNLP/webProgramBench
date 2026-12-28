from importlib import import_module
from pathlib import Path
from subprocess import CompletedProcess
import sys
from unittest.mock import Mock, call

import pytest
from AutoTestSuiteV2.shared.lib_io import write_json
from wcs_cli import Settings
from wcs_resource_manager.ledger import ResourceError

pytest.importorskip("wcs_task")
from wcs_task import Task

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
environment = import_module("workflows.multi-pipeline.environment")


def missing(image):
    return ResourceError("image_unavailable", f"Cannot inspect {image}", data={"missing_image": image})


@pytest.fixture
def analysis(tmp_path, monkeypatch):
    task = Task.initialize(tmp_path / "task")
    recipe = tmp_path / "securo.yaml"
    recipe.write_text("metadata: {website: securo}\nprojects: {website: [compose.yaml]}\n")
    settings = Settings(tmp_path, {})
    monkeypatch.setattr(environment, "current_settings", lambda: settings)
    monkeypatch.setattr(environment, "get_run_logger", Mock())
    connection = Mock()
    connection.run.return_value = CompletedProcess([], 0, "", "")
    monkeypatch.setattr(environment, "docker_connection", lambda: connection)
    prepare = Mock()
    monkeypatch.setattr(Task, "prepare_experiment", prepare)
    return task, recipe, prepare, connection.run


def test_analysis_retries_render_after_each_missing_image(analysis):
    task, recipe, prepare, pull = analysis
    result = {"directory": "rendered"}
    prepare.side_effect = [missing("pgvector/pgvector:pg16"), missing("redis:8-alpine"), result]

    assert environment.analysis_task.fn(task.directory, recipe.name) == result
    assert pull.call_args_list == [
        call(["pull", "--", "pgvector/pgvector:pg16"], text=True),
        call(["pull", "--", "redis:8-alpine"], text=True),
    ]
    assert prepare.call_count == 3
    assert all(attempt == prepare.call_args_list[0] for attempt in prepare.call_args_list)


@pytest.mark.parametrize("pull_fails", [False, True])
def test_analysis_surfaces_failure_without_pulling_same_image_twice(analysis, pull_fails):
    task, recipe, prepare, pull = analysis
    error = missing("redis:8-alpine")
    prepare.side_effect = error
    if pull_fails:
        pull.return_value = CompletedProcess([], 1, "", "registry unavailable")

    with pytest.raises(ResourceError) as failure:
        environment.analysis_task.fn(task.directory, recipe.name)
    pull.assert_called_once()
    assert prepare.call_count == (1 if pull_fails else 2)
    assert failure.value.code == ("image_pull_failed" if pull_fails else error.code)
    if pull_fails:
        assert "registry unavailable" in str(failure.value)


def test_analysis_does_not_pull_for_other_inspection_failures(analysis):
    task, recipe, prepare, pull = analysis
    error = ResourceError("image_unavailable", "Docker API unavailable")
    prepare.side_effect = error
    with pytest.raises(ResourceError) as failure:
        environment.analysis_task.fn(task.directory, recipe.name)
    assert failure.value is error
    assert prepare.call_count == 1
    pull.assert_not_called()


def test_first_group_starts_the_reused_analysis_experiment(analysis, tmp_path, monkeypatch):
    task, recipe, prepare, _ = analysis
    rendered = tmp_path / "analysis"
    rendered.mkdir()
    (rendered / "experiment.yaml").write_text("metadata: {website: securo}\n")
    partition = rendered / "AutoTestSuiteV2/MultiPartition/output/partition.json"
    plan = {"groups": [{"role": "group-1", "accepted": [{"suite": "example"}]}]}
    write_json(partition, plan)
    bind = Mock(return_value={"directory": str(rendered), "name": "group-1"})
    monkeypatch.setattr(Task, "bind_experiment", bind)
    up = Mock(return_value={"directory": str(rendered), "reservation_state": "reserved"})
    monkeypatch.setattr(environment, "up", up)
    copy = Mock()
    monkeypatch.setattr(environment, "copy_inputs", copy)

    def location(directory, service, pipeline):
        up.assert_called_once_with(str(rendered), environment.current_settings())
        assert directory == str(rendered)
        return rendered / "workspace" / pipeline, "/workspace/" + pipeline

    monkeypatch.setattr(environment, "_location", location)
    result = environment.group_task.fn(task.directory, recipe.name, rendered, partition, "group-1", "ground/ground")
    assert result["reservation_state"] == "reserved"
    bind.assert_called_once_with("group-1", rendered)
    copy.assert_called_once_with(partition.parents[2], rendered / "workspace/AutoTestSuiteV2", plan, plan["groups"][0])
    prepare.assert_not_called()
