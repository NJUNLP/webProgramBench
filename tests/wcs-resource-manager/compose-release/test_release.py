import json
import shutil
from pathlib import Path

import pytest
from wcs_cli import Settings
from wcs_cli import output
from wcs_resource_manager import compose_render as module
from wcs_resource_manager.cli import main
from wcs_resource_manager.ledger import Ledger, ResourceError, local_identity
from wcs_resource_manager.observed import (
    DockerInventory as Inventory,
)
from render_support import simple_model


def DockerInventory(daemon, **kwargs):
    return Inventory(
        daemon, **{**dict(networks=(), containers=(), volumes=()), **kwargs}
    )


def db(settings, client):
    return Ledger(
        settings.path("WCS_RESOURCE_STATE_DIR"), local_identity(client), create=False
    )


def test_paths_receipt_files_preserved_new_borrower(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch
):
    source = batch_factory()
    run = tmp_path / "run"
    result = module.render_compose(source, run, settings)
    files = {p.name: p.read_bytes() for p in run.glob("*.yaml")}
    copied = tmp_path / "copy"
    shutil.copytree(run, copied)
    with pytest.raises(ResourceError) as exc:
        module.release_compose(copied, settings)
    assert exc.value.code == "reservation_not_found"
    (run / "zeta.compose.yaml").write_text("debug changed")
    minimal = Settings(tmp_path, {"WCS_RESOURCE_STATE_DIR": "state"})
    monkeypatch.chdir(tmp_path)
    released = module.release_compose("run", minimal)
    assert released["released_borrowings_count"] == len(result["borrowings"])
    assert (run / "zeta.compose.yaml").read_text() == "debug changed"
    assert (run / "alpha.compose.yaml").read_bytes() == files["alpha.compose.yaml"]
    other = module.render_compose(source, tmp_path / "other", settings)
    assert {r["key"] for r in result["resources"] if r["kind"] == "host_port"} == {
        r["key"] for r in other["resources"] if r["kind"] == "host_port"
    }
    retry = module.release_compose(run, minimal)
    assert retry["already_released"] and not retry["released_resources"]
    ledger = db(settings, fake_engine[0])
    assert ledger.graph(tmp_path / "other")[0]
    assert ledger.batch(run) == {"workspace": str(run), "phase": "released"}
    ledger.close()
    with pytest.raises(ResourceError) as exc:
        module.render_compose(source, run, settings)
    assert exc.value.code == "destination_in_use"
    shutil.rmtree(run)
    fresh = module.render_compose(source, run, settings)
    assert not fresh["reused"]
    shutil.rmtree(run)
    assert not module.release_compose(run, minimal)["already_released"]


def test_missing_database_does_not_initialize(tmp_path, settings, fake_engine):
    with pytest.raises(ResourceError) as exc:
        module.release_compose(tmp_path / "unknown", settings)
    assert exc.value.code == "reservation_not_found"
    assert not settings.path("WCS_RESOURCE_STATE_DIR").exists()


def test_released_neighbors_coalesce_for_larger_subnet(
    tmp_path, settings, fake_engine, batch_factory
):
    source = batch_factory({"p": simple_model()})
    destinations = [tmp_path / name for name in ("first", "second", "third")]
    results = [module.render_compose(source, path, settings) for path in destinations]
    assert [
        next(r["key"] for r in result["resources"] if r["kind"] == "subnet")
        for result in results
    ] == ["10.240.0.0/29", "10.240.0.8/29", "10.240.0.16/29"]
    third_before = (destinations[2] / "p.compose.yaml").read_bytes()
    for path in destinations[:2]:
        module.release_compose(path, settings)
    wide = simple_model()
    wide["networks"]["net"]["ipam"]["config"][0]["subnet"] = "{{ auto:28 }}"
    result = module.render_compose(
        batch_factory({"p": wide}, "wide-input"), tmp_path / "wide", settings
    )
    assert next(r["key"] for r in result["resources"] if r["kind"] == "subnet") == "10.240.0.0/28"
    assert (destinations[2] / "p.compose.yaml").read_bytes() == third_before


def test_released_endpoint_becomes_a_single_address_hole(
    tmp_path, settings, fake_engine, batch_factory
):
    provider = simple_model()
    provider["networks"]["net"]["ipam"]["config"][0]["subnet"] = "{{ auto:28 }}"
    result = module.render_compose(
        batch_factory({"p": provider}), tmp_path / "provider", settings
    )
    network = next(r["key"] for r in result["resources"] if r["kind"] == "network")
    consumer = simple_model()
    consumer["networks"]["net"] = {"external": True, "name": network}
    source = batch_factory({"p": consumer}, "consumer-input")
    first = module.render_compose(source, tmp_path / "first", settings)
    module.render_compose(source, tmp_path / "second", settings)
    module.release_compose(tmp_path / "first", settings)
    third = module.render_compose(source, tmp_path / "third", settings)
    assert {
        r["key"] for r in first["resources"] if r["kind"] == "ip_address"
    } == {
        r["key"] for r in third["resources"] if r["kind"] == "ip_address"
    }


@pytest.mark.parametrize(
    "kind,state",
    [
        ("container", "running"),
        ("container", "created"),
        ("container", "exited"),
        ("network", None),
        ("volume", None),
    ],
)
def test_object_blocks_atomically_no_writes(
    tmp_path, settings, fake_engine, batch_factory, kind, state
):
    client, observation = fake_engine
    result = module.render_compose(batch_factory(), tmp_path / "run", settings)
    resources = [r for r in result["resources"] if r["kind"] == kind]
    if kind == "volume":
        # Create a named-volume batch for this case.
        m = simple_model()
        m["volumes"] = {"state": {}}
        m["services"]["worker"]["volumes"] = [
            {"type": "volume", "source": "state", "target": "/data"}
        ]
        module.release_compose(tmp_path / "run", settings)
        result = module.render_compose(
            batch_factory({"p": m}, "volume-input"), tmp_path / "volume-run", settings
        )
        resources = [r for r in result["resources"] if r["kind"] == kind]
        run = tmp_path / "volume-run"
    else:
        run = tmp_path / "run"
    obj = {
        "name": resources[0]["key"],
        "project": result["projects"][0]["name"],
        "workspace": str(run),
        "state": state,
        "mounts": [],
        "networks": [],
    }
    kwargs = {kind + "s": (obj,)}
    observation["inventory"] = DockerInventory({"id": "test-engine"}, **kwargs)
    ledger = db(settings, client)
    before = ledger.graph()
    ledger.close()
    client.reset_mock()
    with pytest.raises(ResourceError) as exc:
        module.release_compose(run, settings)
    assert exc.value.conflict and exc.value.code == "release_blocked"
    ledger = db(settings, client)
    assert ledger.graph() == before
    ledger.close()
    assert (
        not client.containers.mock_calls
        and not client.networks.mock_calls
        and not client.volumes.mock_calls
    )


def test_external_provider_consumers_and_read_only_volumes(
    tmp_path, settings, fake_engine, batch_factory
):
    provider = simple_model()
    provider["volumes"] = {"assets": {}}
    provider["services"]["worker"]["volumes"] = [
        {"type": "volume", "source": "assets", "target": "/assets", "read_only": True}
    ]
    result = module.render_compose(
        batch_factory({"p": provider}), tmp_path / "provider", settings
    )
    network = next(r["key"] for r in result["resources"] if r["kind"] == "network")
    volume = next(r["key"] for r in result["resources"] if r["kind"] == "volume")
    consumer = simple_model()
    consumer["networks"]["net"] = {"external": True, "name": network}
    consumer["volumes"] = {"assets": {"external": True, "name": volume}}
    consumer["services"]["worker"]["volumes"] = [
        {"type": "volume", "source": "assets", "target": "/assets", "read_only": True}
    ]
    module.render_compose(
        batch_factory({"consumer": consumer}, "consumer"),
        tmp_path / "consumer-run",
        settings,
    )
    with pytest.raises(ResourceError) as exc:
        module.release_compose(tmp_path / "provider", settings)
    assert exc.value.code == "release_blocked" and exc.value.data["blockers"]
    module.release_compose(tmp_path / "consumer-run", settings)
    ledger = db(settings, fake_engine[0])
    assert ledger.graph(tmp_path / "provider")[0]
    ledger.close()
    module.release_compose(tmp_path / "provider", settings)


def test_incomplete_observation_and_transaction_rollback(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch
):
    client, observation = fake_engine
    module.render_compose(batch_factory(), tmp_path / "run", settings)
    observation["inventory"] = DockerInventory(
        {"id": "test-engine"}, warnings=({"code": "changed"},)
    )
    with pytest.raises(ResourceError) as exc:
        module.release_compose(tmp_path / "run", settings)
    assert not exc.value.conflict
    observation["inventory"] = DockerInventory({"id": "test-engine"})
    ledger = db(settings, client)
    before = ledger.graph()
    ledger.db.execute(
        "CREATE TRIGGER fail_delete BEFORE DELETE ON borrowings BEGIN SELECT RAISE(ABORT,'injected transaction failure'); END"
    )
    ledger.close()
    with pytest.raises(ResourceError):
        module.release_compose(tmp_path / "run", settings)
    ledger = db(settings, client)
    assert ledger.graph() == before
    ledger.db.execute("DROP TRIGGER fail_delete")
    ledger.close()
    assert (
        module.release_compose(tmp_path / "run", settings)["reservation_state"]
        == "released"
    )


def test_ownership_mismatch_and_related_mount(
    tmp_path, settings, fake_engine, batch_factory
):
    m = simple_model()
    m["services"]["worker"]["volumes"] = [
        {"type": "bind", "source": "{{ auto }}", "target": "/output"}
    ]
    data = module.render_compose(batch_factory({"p": m}), tmp_path / "run", settings)
    network = next(r["key"] for r in data["resources"] if r["kind"] == "network")
    fake_engine[1]["inventory"] = DockerInventory(
        {"id": "test-engine"},
        networks=({"name": network, "project": "foreign", "workspace": "foreign"},),
    )
    with pytest.raises(ResourceError) as exc:
        module.release_compose(tmp_path / "run", settings)
    assert exc.value.code == "release_blocked"
    path = next(r["key"] for r in data["resources"] if r["kind"] == "bind_path")
    foreign = {
        "name": "foreign",
        "project": "foreign",
        "mounts": [{"type": "bind", "source": path}],
        "networks": [],
    }
    fake_engine[1]["inventory"] = DockerInventory(
        {"id": "test-engine"}, containers=(foreign,)
    )
    with pytest.raises(ResourceError):
        module.release_compose(tmp_path / "run", settings)


def test_cli_output_failure_after_commit_and_pool_independence(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch, capsys
):
    module.render_compose(batch_factory(), tmp_path / "run", settings)
    (tmp_path / ".env").write_text(
        "WCS_RESOURCE_STATE_DIR=state\nWCS_RESOURCE_IPV4_POOLS=invalid-unused\n"
    )
    monkeypatch.chdir(tmp_path)
    original = output.os.replace

    def fail(source, destination):
        if str(source).endswith(".tmp"):
            raise OSError("late output failure")
        return original(source, destination)

    monkeypatch.setattr(output.os, "replace", fail)
    assert (
        main(["compose", "release", "run", "-o", "human", "-o", "json=result.json"])
        == 1
    )
    assert "Released:" in capsys.readouterr().out
    monkeypatch.setattr(output.os, "replace", original)
    assert main(["compose", "release", "run", "-o", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["already_released"]
    assert main(["compose", "release", "unknown", "-o", "json"]) == 1
    assert (
        json.loads(capsys.readouterr().out)["errors"][0]["code"]
        == "reservation_not_found"
    )


def test_two_release_processes_same_workspace(
    tmp_path, settings, fake_engine, batch_factory
):
    import subprocess
    import sys

    module.render_compose(batch_factory(), tmp_path / "run", settings)
    gate = tmp_path / "release-gate"
    worker = Path(__file__).with_name("release_worker.py")
    processes = []
    streams = []
    try:
        for i in range(2):
            pair = (
                (tmp_path / f"release-{i}.stdout").open("w"),
                (tmp_path / f"release-{i}.stderr").open("w"),
            )
            streams.append(pair)
            processes.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        str(worker),
                        str(tmp_path / "run"),
                        str(settings.path("WCS_RESOURCE_STATE_DIR")),
                        str(gate),
                    ],
                    stdout=pair[0],
                    stderr=pair[1],
                    cwd=tmp_path,
                )
            )
        gate.touch()
        assert [p.wait(timeout=30) for p in processes] == [0, 0]
    finally:
        for p in processes:
            if p.poll() is None:
                p.kill()
                p.wait()
        for pair in streams:
            for stream in pair:
                stream.close()
    results = [
        json.loads((tmp_path / f"release-{i}.stdout").read_text()) for i in range(2)
    ]
    assert sorted(r["already_released"] for r in results) == [False, True]
    ledger = db(settings, fake_engine[0])
    assert ledger.graph() == ([], [])
    ledger.close()
