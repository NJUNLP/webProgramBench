from dataclasses import replace
from unittest.mock import Mock
import pytest
from exp_unit_support import populate
from wcs_exp.operations import destroy
from wcs_resource_manager.workspace import Workspace
from wcs_resource_manager.ledger import ResourceError


def test_unstarted_and_repeated_destroy_retains_files(registered):
    directory, settings, *_ = registered
    result = destroy(directory, settings)
    assert result["reservation_state"] == "released"
    assert (directory / "zeta.compose.yaml").exists()
    assert destroy(directory, settings)["already_released"]


def test_consumers_block_before_stop_and_closing_disallows_new_borrowers(registered):
    directory, settings, client, obs, data, connection = registered
    populate(registered)
    with Workspace(directory, settings) as workspace:
        network = next(r for r in workspace.resources if r["kind"] == "network")
        consumer = directory.parent / "consumer"
        with workspace.ledger.transaction():
            workspace.ledger.reserve(
                consumer,
                {},
                [{**network, "attributes": {"external": True}}],
                [
                    {
                        "resource_id": network["id"],
                        "project": "consumer",
                        "service": None,
                        "usage": "reference",
                        "details": {},
                    }
                ],
            )
        workspace.ledger.confirm(consumer, "reserved", {})
    with pytest.raises(ResourceError) as exc:
        destroy(directory, settings)
    assert exc.value.code == "consumer_conflict"
    connection.run.assert_not_called()
    with Workspace(directory, settings) as workspace:
        workspace.ledger.release(consumer, lambda *_: [])
        workspace.ledger.begin_closing(directory)
        with workspace.ledger.transaction():
            with pytest.raises(ResourceError) as exc:
                workspace.ledger.reserve(
                    consumer,
                    {},
                    [{**network, "attributes": {"external": True}}],
                    [
                        {
                            "resource_id": network["id"],
                            "project": "consumer",
                            "service": None,
                            "usage": "reference",
                            "details": {},
                        }
                    ],
                )
            assert exc.value.code == "provider_unavailable"


def test_cleanup_failure_retains_closing_then_resumes_precise_ids(registered):
    directory, settings, client, obs, _, connection = registered
    populate(registered)
    (directory / "zeta.compose.yaml").unlink()
    client.containers.get.return_value.stop.side_effect = RuntimeError(
        "injected interruption"
    )
    with pytest.raises(RuntimeError):
        destroy(directory, settings)
    with Workspace(directory, settings, readonly=True) as workspace:
        assert workspace.batch["phase"] == "closing" and workspace.resources
    client.containers.get.return_value.stop.side_effect = None
    # Simulate successful Engine removals before the final inventory/release.
    initial = obs["inventory"]
    client.networks.get.return_value.remove.side_effect = lambda: obs.update(
        inventory=replace(initial, containers=(), networks=())
    )
    result = destroy(directory, settings)
    assert result["reservation_state"] == "released"
    client.containers.get.assert_called_with("owned-container")
    client.networks.get.assert_called_with("owned-network")
    assert not client.images.remove.called


def test_external_endpoint_blocks_all_cleanup(registered):
    directory, settings, _, obs, _, connection = registered
    container, network = populate(registered)
    obs["inventory"] = replace(
        obs["inventory"],
        networks=({**network, "endpoints": [{"container_id": "foreign"}]},),
    )
    with pytest.raises(ResourceError) as exc:
        destroy(directory, settings)
    assert exc.value.code == "cleanup_blocked"
    connection.run.assert_not_called()


def test_cleanup_done_release_interrupted_then_retry(registered, monkeypatch):
    directory, settings, *_ = registered
    original = Workspace.release
    monkeypatch.setattr(
        Workspace,
        "release",
        lambda self: (_ for _ in ()).throw(ResourceError("injected", "before release")),
    )
    with pytest.raises(ResourceError):
        destroy(directory, settings)
    with Workspace(directory, settings, readonly=True) as workspace:
        assert workspace.batch["phase"] == "closing" and workspace.resources
    monkeypatch.setattr(Workspace, "release", original)
    assert destroy(directory, settings)["reservation_state"] == "released"


def test_release_rechecks_when_a_scoped_container_disappears(registered, monkeypatch):
    from wcs_resource_manager import compose_render, workspace

    directory, settings, _, observation, _, _ = registered
    complete = observation["inventory"]
    transient = replace(complete, warnings=({"code": "container_disappeared"},))
    observe = Mock(side_effect=[complete, transient, complete])
    monkeypatch.setattr(workspace, "collect_docker_inventory", observe)
    monkeypatch.setattr(compose_render, "collect_docker_inventory", observe)
    assert destroy(directory, settings)["reservation_state"] == "released"
    assert observe.call_count == 3


def test_committed_release_then_output_failure_and_name_reuse(registered, monkeypatch):
    from wcs_cli import output
    from wcs_exp.cli import main
    from wcs_exp.operations import status

    directory, settings, client, obs, data, connection = registered
    monkeypatch.chdir(settings.cwd)
    (settings.cwd / ".env").write_text("WCS_RESOURCE_STATE_DIR=state\n")
    monkeypatch.setattr(
        output.os,
        "replace",
        lambda *_: (_ for _ in ()).throw(OSError("publication failed")),
    )
    assert main(["destroy", str(directory), "-o", "json=result.json"]) == 1
    with Workspace(directory, settings, readonly=True) as workspace:
        assert workspace.batch["phase"] == "released" and not workspace.resources
    assert status(directory, settings)["projects"] == []
    container, network = populate(registered)
    obs["inventory"] = replace(
        obs["inventory"],
        containers=({**container, "workspace": "another"},),
        networks=({**network, "workspace": "another"},),
    )
    connection.run.reset_mock()
    assert destroy(directory, settings)["already_released"]
    connection.run.assert_not_called()
