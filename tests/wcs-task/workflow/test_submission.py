from pathlib import Path
from unittest.mock import Mock
import pytest
pytest.importorskip("wcs_task", reason="Install the optional task extra")

from wcs_cli import Settings
from wcs_task import Task, TaskError
from wcs_task.workflow import run


def test_submission_preserves_native_parameters_and_context(tmp_path, monkeypatch):
    from wcs_exp import workflow
    task = Task.initialize(tmp_path / "task")
    settings = Settings(tmp_path, {})
    submit = Mock(return_value=({"run_id": "native"}, 0))
    monkeypatch.setattr(workflow, "run", submit)
    parameters = {"experiment": "/existing/experiment"}
    assert run("flow.py:run", task.directory, parameters, settings, detach=True)[0]["run_id"] == "native"
    submit.assert_called_once_with("flow.py:run", str(task.directory), parameters, settings, detach=True)
    assert task.describe()["experiments"] == {}


def test_missing_task_is_not_submitted(tmp_path, monkeypatch):
    from wcs_exp import workflow
    submit = Mock()
    monkeypatch.setattr(workflow, "run", submit)
    with pytest.raises(TaskError):
        run("flow.py:run", tmp_path / "missing", {}, Settings(tmp_path, {}))
    submit.assert_not_called()
    assert not (tmp_path / "missing").exists()
