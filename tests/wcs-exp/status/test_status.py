import json
from dataclasses import replace
from exp_unit_support import populate
from wcs_exp.operations import status
import pytest


def test_health_and_state_are_observations_not_failure(registered):
    directory, settings, _, obs, *_ = registered
    initial = status(directory, settings)
    assert initial["projects"][0]["services"][0]["state"] == "missing"
    container, _ = populate(registered)
    obs["inventory"] = replace(
        obs["inventory"], containers=({**container, "health": "unhealthy"},)
    )
    (directory / "zeta.compose.yaml").write_text("modified")
    data = status(directory, settings)
    assert data["projects"][0]["services"][0]["health"] == "unhealthy"
    assert data["drift"][0]["code"] == "workspace_drift"


@pytest.mark.parametrize('state,code,condition,completed', [
    ('exited', 0, 'service_completed_successfully', True),
    ('exited', 1, 'service_completed_successfully', False),
    ('running', 0, 'service_completed_successfully', False),
    ('exited', 0, 'service_started', False),
])
def test_completion_requires_native_dependency_and_success(registered, monkeypatch, state, code, condition, completed):
    from wcs_resource_manager.workspace import Workspace
    from wcs_resource_manager.observed import _container
    directory, settings, _, obs, *_ = registered
    container, _ = populate(registered)
    observed = _container({'Id': 'task', 'State': {'Status': state, 'ExitCode': code}})
    obs['inventory'] = replace(obs['inventory'], containers=({**container, 'state': state,
        'exit_code': observed['exit_code']},))
    monkeypatch.setattr(Workspace, 'capture', lambda self: {'zeta': {'services': {
        'consumer': {'depends_on': {'worker': {'condition': condition}}}}}})
    data = status(directory, settings)
    service = data['projects'][0]['services'][0]
    assert service['state'] == state
    assert service['completed'] is completed
    assert service['exit_code'] == (code if state == 'exited' else None)
