import json
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from docker.errors import NotFound
from exp_unit_support import populate
from wcs_cli import Settings
from wcs_resource_manager.ledger import Ledger, ResourceError, encoded
from wcs_resource_manager.workspace import Workspace, dependency_order


def test_frozen_input_independent_of_source_and_pools(registered):
    directory, settings, client, obs, data, connection = registered
    shutil.rmtree(Path(data["assembled_directory"]))
    minimal = Settings(settings.cwd, {"WCS_RESOURCE_STATE_DIR": "state"})
    with Workspace(directory, minimal, readonly=True) as workspace:
        assert workspace.read_experiment()["projects"] == {"zeta": ["source-no-longer-needed"]}
        assert workspace.capture()["zeta"]["name"] == data["projects"][0]["name"]
        assert workspace.batch["phase"] == "reserved"
    copy = directory.parent / "copy"
    shutil.copytree(directory, copy)
    with pytest.raises(ResourceError, match="No reservation"):
        Workspace(copy, minimal, readonly=True)


@pytest.mark.parametrize("remove", [False, True])
def test_definition_drift_uses_existing_frozen_boundary(registered, remove):
    directory, settings, *_ = registered
    path = directory / "experiment.yaml"
    if remove:
        path.unlink()
    else:
        path.write_bytes(path.read_bytes() + b"# changed\n")
    with Workspace(directory, settings, readonly=True) as workspace:
        with pytest.raises(ResourceError, match="experiment.yaml"):
            workspace.read_experiment()
        with pytest.raises(ResourceError, match="experiment.yaml"):
            workspace.capture()
        assert workspace.batch["phase"] == "reserved"


def test_legacy_batch_retains_lifecycle_and_has_no_business_snapshot(registered):
    from wcs_exp import operations

    directory, settings, *_ = registered
    with Workspace(directory, settings) as workspace:
        payload = {key: value for key, value in workspace.batch.items() if key not in ("workspace", "phase", "experiment_digest")}
        workspace.ledger.confirm(directory, "reserved", payload)
    (directory / "experiment.yaml").unlink()
    with Workspace(directory, settings) as workspace:
        assert workspace.capture()["zeta"]["name"]
        with pytest.raises(ResourceError) as error:
            workspace.read_experiment()
        assert error.value.code == "experiment_snapshot_missing"
    assert operations.status(directory, settings)["reservation_state"] == "reserved"
    operations.stop(directory, settings)
    assert operations.destroy(directory, settings)["reservation_state"] == "released"


@pytest.mark.parametrize("change", ["missing", "modified", "extra"])
def test_frozen_drift_but_cleanup_identity_retained(registered, change):
    directory, settings, *_ = registered
    if change == "missing":
        (directory / "zeta.compose.yaml").unlink()
    elif change == "modified":
        (directory / "zeta.compose.yaml").write_text("services: {}")
    else:
        (directory / "extra.compose.yml").write_text("services: {}")
    with Workspace(directory, settings, readonly=True) as workspace:
        with pytest.raises(ResourceError):
            workspace.capture()
        assert workspace.projects[0]["group"] == "zeta"


def test_stable_topology_and_cycle():
    projects = [{"name": p} for p in ("consumer", "independent", "provider")]
    uses = [
        {"resource_id": "network", "project": "provider", "usage": "create"},
        {"resource_id": "network", "project": "consumer", "usage": "reference"},
    ]
    assert dependency_order(projects, [], uses) == [
        "independent",
        "provider",
        "consumer",
    ]
    uses += [
        {"resource_id": "volume", "project": "consumer", "usage": "create"},
        {"resource_id": "volume", "project": "provider", "usage": "reference"},
    ]
    with pytest.raises(ResourceError) as exc:
        dependency_order(projects, [], uses)
    assert exc.value.code == "dependency_cycle"


def test_owned_unique_container_and_complete_observation(registered):
    directory, settings, _, obs, *_ = registered
    container, _ = populate(registered)
    with Workspace(directory, settings, readonly=True) as workspace:
        assert workspace.locate("zeta/worker")["id"] == container["id"]
        obs["inventory"] = replace(
            obs["inventory"], containers=({**container, "workspace": "foreign"},)
        )
        with pytest.raises(ResourceError) as exc:
            workspace.locate("zeta/worker")
        assert exc.value.conflict
        obs["inventory"] = replace(
            obs["inventory"], containers=(container, {**container, "id": "replica"})
        )
        with pytest.raises(ResourceError):
            workspace.locate("zeta/worker", inventory=obs["inventory"])
        obs["inventory"] = replace(
            obs["inventory"], warnings=({"code": "disappeared"},)
        )
        with pytest.raises(ResourceError) as exc:
            workspace.observe()
        assert exc.value.code == "incomplete_docker_observation"


def test_targeted_lookup_inspects_only_the_reserved_container(registered, monkeypatch):
    from wcs_resource_manager import workspace as workspace_api
    from wcs_resource_manager.observed import PROJECT_LABEL, SERVICE_LABEL, WORKSPACE_LABEL, inspect_container

    directory, settings, client, *_ = registered
    container, _ = populate(registered)
    monkeypatch.setattr(workspace_api, "inspect_container", inspect_container)
    client.api.inspect_container.return_value = {
        "Id": container["id"], "Name": "/" + container["name"], "State": {"Status": "running"},
        "Config": {"Labels": {PROJECT_LABEL: container["project"], SERVICE_LABEL: "worker",
                              WORKSPACE_LABEL: str(directory)}},
    }
    with Workspace(directory, settings, readonly=True) as workspace:
        monkeypatch.setattr(workspace, "observe", lambda: pytest.fail("service lookup scanned the daemon"))
        assert workspace.locate("zeta/worker", running=True)["id"] == container["id"]
    client.api.inspect_container.assert_called_once_with(container["name"])
    client.api.containers.assert_not_called()


def test_registered_inventory_does_not_list_any_docker_objects(registered):
    from wcs_resource_manager.observed import collect_docker_inventory

    _, _, client, *_ = registered
    client.api.info.return_value = {"ID": "test-engine"}
    client.api.inspect_container.return_value = {"Id": "one", "Name": "/known"}
    client.api.inspect_volume.side_effect = NotFound("not created yet")
    inventory = collect_docker_inventory(client, names={"container": {"known"}, "volume": {"missing"}})
    assert [obj["id"] for obj in inventory.containers] == ["one"]
    assert inventory.volumes == () and inventory.warnings == ()
    client.api.containers.assert_not_called()
    client.api.networks.assert_not_called()
    client.api.volumes.assert_not_called()


def test_batch_cleanup_lists_only_resources_related_to_the_batch(registered):
    from wcs_resource_manager.observed import batch_inventory_scope, collect_docker_inventory

    directory, settings, client, *_ = registered
    client.api.info.return_value = {"ID": "test-engine"}
    client.api.networks.return_value = []
    client.api.containers.return_value = []
    client.api.volumes.return_value = {"Volumes": []}
    with Workspace(directory, settings, readonly=True) as workspace:
        scope = batch_inventory_scope(workspace.batch, workspace.resources, workspace.uses, check="cleanup")
    assert scope["names"]["container"] and scope["names"]["network"]
    assert scope["container_filters"] == [("network", sorted(scope["names"]["network"]))]
    for inspect in (client.api.inspect_container, client.api.inspect_network):
        inspect.side_effect = NotFound("not created yet")
    inventory = collect_docker_inventory(client, **scope)
    assert not inventory.warnings
    for endpoint in (client.api.containers, client.api.networks, client.api.volumes):
        assert endpoint.called and all(call.kwargs["filters"] for call in endpoint.call_args_list)


def test_preflight_reuses_verified_objects_and_preserves_foreign_conflicts(registered):
    directory, settings, _, obs, data, *_ = registered
    container, network = populate(registered)
    with Workspace(directory, settings) as workspace:
        assert workspace.preflight(workspace.observe()) == [data["projects"][0]["name"]]
        foreign = {
            **container,
            "id": "foreign",
            "name": "foreign",
            "project": "foreign",
            "workspace": None,
            "ports": [
                {
                    "protocol": "tcp",
                    "host_ip": "0.0.0.0",
                    "host_port": next(
                        r["attributes"]["published"]
                        for r in data["resources"]
                        if r["kind"] == "host_port"
                    ),
                    "container_port": 80,
                }
            ],
        }
        obs["inventory"] = replace(obs["inventory"], containers=(container, foreign))
        with pytest.raises(ResourceError) as exc:
            workspace.preflight(workspace.observe())
        assert exc.value.conflict and any(
            c["code"] == "host_port_in_use" for c in exc.value.data["conflicts"]
        )


def _downgrade(path):
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE old_batches (workspace TEXT PRIMARY KEY, phase TEXT NOT NULL CHECK(phase IN ('preparing','prepared','reserved','released')), payload TEXT NOT NULL)"
    )
    db.execute("INSERT INTO old_batches SELECT * FROM batches")
    db.execute("DROP TABLE batches")
    db.execute("ALTER TABLE old_batches RENAME TO batches")
    db.execute("UPDATE metadata SET value='1' WHERE key='schema'")
    db.commit()
    db.close()


def test_readonly_schema_one_then_atomic_migration(registered):
    directory, settings, *_ = registered
    path = settings.path("WCS_RESOURCE_STATE_DIR") / "ledger.sqlite3"
    _downgrade(path)
    before = path.read_bytes()
    with Workspace(directory, settings, readonly=True) as workspace:
        graph = workspace.ledger.graph()
        batch = workspace.batch
    assert path.read_bytes() == before
    with Workspace(directory, settings) as workspace:
        assert workspace.ledger.graph() == graph
        assert workspace.batch == batch
        assert not workspace.ledger.db.execute("PRAGMA foreign_key_check").fetchall()
        assert (
            workspace.ledger.db.execute(
                "SELECT value FROM metadata WHERE key='schema'"
            ).fetchone()[0]
            == "2"
        )
        workspace.ledger.begin_closing(directory)
        assert workspace.ledger.batch(directory)["phase"] == "closing"


def test_migration_rolls_back_and_checks_identity_first(registered, monkeypatch):
    directory, settings, *_ = registered
    path = settings.path("WCS_RESOURCE_STATE_DIR") / "ledger.sqlite3"
    _downgrade(path)
    original = Ledger._migrate

    def fail(self):
        original(self)
        raise RuntimeError("injected migration failure")

    monkeypatch.setattr(Ledger, "_migrate", fail)
    with pytest.raises(RuntimeError):
        Workspace(directory, settings)
    db = sqlite3.connect(path)
    assert (
        db.execute("SELECT value FROM metadata WHERE key='schema'").fetchone()[0] == "1"
    )
    assert not db.execute(
        "SELECT name FROM sqlite_master WHERE name='batches_v2'"
    ).fetchall()
    db.execute(
        "UPDATE metadata SET value=? WHERE key='identity'",
        (encoded({"host": "other", "daemon": "other"}),),
    )
    db.commit()
    db.close()
    with pytest.raises(ResourceError) as exc:
        Workspace(directory, settings)
    assert exc.value.code == "ledger_identity_mismatch"


def test_closing_phase_blocks_new_provider_references(registered):
    directory, settings, *_ = registered
    with Workspace(directory, settings) as workspace:
        workspace.ledger.begin_closing(directory)
        assert workspace.ledger.graph(directory)[0]
        with pytest.raises(ResourceError):
            with workspace.operation():
                pass


def test_oneoff_excluded_and_network_configuration_verified(registered):
    directory, settings, _, obs, *_ = registered
    container, network = populate(registered)
    obs["inventory"] = replace(
        obs["inventory"],
        containers=(container, {**container, "id": "run-oneoff", "oneoff": True}),
    )
    with Workspace(directory, settings) as workspace:
        assert workspace.locate("zeta/worker")["id"] == container["id"]
        obs["inventory"] = replace(
            obs["inventory"],
            containers=(container,),
            networks=({**network, "driver": "other"},),
        )
        with pytest.raises(ResourceError) as exc:
            workspace.preflight(workspace.observe())
        assert exc.value.code == "config_drift"


def test_cross_batch_provider_must_exist_and_match_ledger(registered, batch_factory):
    from render_support import simple_model
    from wcs_resource_manager import compose_render

    directory, settings, client, obs, data, connection = registered
    container, network = populate(registered)
    consumer = simple_model()
    consumer["networks"]["net"] = {"external": True, "name": network["name"]}
    source = batch_factory({"consumer": consumer}, name="consumer-assembled")
    destination = directory.parent / "consumer-experiment"
    compose_render.render_compose(source, destination, settings)
    with Workspace(destination, settings) as workspace:
        workspace.preflight(workspace.observe())
        obs["inventory"] = replace(obs["inventory"], networks=())
        with pytest.raises(ResourceError) as exc:
            workspace.preflight(workspace.observe())
        assert exc.value.code == "provider_unavailable"
        obs["inventory"] = replace(
            obs["inventory"], networks=({**network, "driver": "unexpected"},)
        )
        with pytest.raises(ResourceError) as exc:
            workspace.preflight(workspace.observe())
        assert exc.value.code == "provider_unavailable"


@pytest.mark.parametrize(
    "field,value", [("project", "another"), ("service", "another"), ("oneoff", True)]
)
def test_expected_name_with_different_labels_is_ownership_conflict(
    registered, field, value
):
    directory, settings, _, obs, *_ = registered
    container, network = populate(registered)
    obs["inventory"] = replace(
        obs["inventory"], containers=({**container, field: value},)
    )
    with Workspace(directory, settings) as workspace:
        with pytest.raises(ResourceError) as exc:
            workspace.locate("zeta/worker")
        assert exc.value.code == "ownership_mismatch" and exc.value.conflict
