import json
import shutil
from pathlib import Path

import pytest
from docker.errors import ImageNotFound
from wcs_cli import Settings
from wcs_resource_manager import compose_render as module
from wcs_resource_manager.cli import main
from wcs_resource_manager.ledger import Ledger, ResourceError, local_identity
from wcs_resource_manager.settings import resource_settings
from render_support import simple_model


def test_image_mount_is_frozen_and_borrowed_read_only(
    tmp_path, settings, fake_engine, batch_factory
):
    from unittest.mock import Mock
    from wcs_recipe.yaml_io import load_yaml

    client, _ = fake_engine
    original = client.images.get.return_value
    mounted = Mock(attrs={"Id": "sha256:" + "b" * 64, "RepoDigests": [], "Config": {}})
    client.images.get.side_effect = lambda name: (
        mounted if name == "example/source:latest" else original
    )
    model = simple_model()
    model["services"]["worker"]["volumes"] = [
        {
            "type": "image",
            "source": "example/source:latest",
            "target": "/source",
            "read_only": True,
            "image": {"subpath": "app"},
        }
    ]
    source = batch_factory({"website": model})
    result = module.render_compose(source, tmp_path / "run", settings)
    mount = load_yaml(tmp_path / "run/website.compose.yaml")["services"]["worker"][
        "volumes"
    ][0]
    assert mount["source"] == mounted.attrs["Id"]
    assert mount["image"]["subpath"] == "app"
    resource = next(
        r
        for r in result["resources"]
        if r["kind"] == "image_tag" and r["key"] == mounted.attrs["Id"]
    )
    assert any(
        b["resource_id"] == resource["id"]
        and b["usage"] == "mount"
        and b["access"] == "read"
        for b in result["borrowings"]
    )


def ledger(settings, client, create=True):
    return Ledger(
        settings.path("WCS_RESOURCE_STATE_DIR"),
        local_identity(client),
        policy=resource_settings(settings).policy,
        create=create,
    )


def test_initialize_identity_schema_policy_and_receipt(
    tmp_path, settings, fake_engine, batch_factory
):
    client, _ = fake_engine
    source = batch_factory()
    module.render_compose(source, tmp_path / "first", settings)
    db = ledger(settings, client)
    db.close()
    with pytest.raises(ResourceError) as exc:
        Ledger(
            settings.path("WCS_RESOURCE_STATE_DIR"),
            {"host": "other", "daemon": "other"},
            create=True,
        )
    assert exc.value.code == "ledger_identity_mismatch"
    changed = Settings(
        tmp_path, {**settings.values, "WCS_RESOURCE_DEFAULT_SUBNET_PREFIX": "30"}
    )
    with pytest.raises(ResourceError) as exc:
        module.render_compose(source, tmp_path / "second", changed)
    assert exc.value.code == "ledger_configuration_mismatch"
    module.release_compose(tmp_path / "first", settings)
    module.render_compose(source, tmp_path / "second", changed)
    db = ledger(changed, client)
    with db.transaction():
        db.db.execute("UPDATE metadata SET value='999' WHERE key='schema'")
    db.close()
    with pytest.raises(ResourceError) as exc:
        ledger(changed, client)
    assert exc.value.code == "ledger_schema_mismatch"


def test_frozen_retry_secret_privacy_changed_input_output_deleted_target(
    tmp_path, settings, fake_engine, batch_factory
):
    source = batch_factory()
    data = module.render_compose(source, tmp_path / "run", settings)
    assert [p["group"] for p in data["projects"]] == ["zeta", "alpha"]
    client, _ = fake_engine
    client.images.get.side_effect = AssertionError(
        "retry must not inspect mutable tags"
    )
    retry = module.render_compose(source, tmp_path / "run", settings)
    assert retry["reused"] and data["assignments"] == retry["assignments"]
    assert retry["projects"] == data["projects"]
    assert "$$HOSTNAME" in (tmp_path / "run/zeta.compose.yaml").read_text()
    db = ledger(settings, client)
    assert len(db.graph()[1]) == len(data["borrowings"])
    dump = "\n".join(db.db.iterdump())
    assert "example-never-persist-business-environment" not in dump
    db.close()
    (source / "alpha.compose.yaml").write_text(
        (source / "alpha.compose.yaml").read_text() + "\n# changed\n"
    )
    with pytest.raises(ResourceError) as exc:
        module.render_compose(source, tmp_path / "run", settings)
    assert exc.value.code == "render_input_mismatch"
    (source / "alpha.compose.yaml").write_text(
        (source / "alpha.compose.yaml").read_text().replace("\n# changed\n", "")
    )
    (tmp_path / "run/alpha.compose.yaml").unlink()
    with pytest.raises(ResourceError) as exc:
        module.render_compose(source, tmp_path / "run", settings)
    assert exc.value.code == "render_output_mismatch"
    shutil.rmtree(tmp_path / "run")
    with pytest.raises(ResourceError) as exc:
        module.render_compose(source, tmp_path / "run", settings)
    assert exc.value.code == "render_output_mismatch"
    db = ledger(settings, client)
    assert db.graph()[0]
    db.close()


def test_full_validation_failure_rolls_back_whole_batch(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch
):
    source = batch_factory()
    original = module.canonical_compose

    def fail_last(path):
        if path.name == "alpha.compose.yaml":
            raise module.ComposeParseError("last project invalid")
        return original(path)

    monkeypatch.setattr(module, "canonical_compose", fail_last)
    with pytest.raises(ResourceError):
        module.render_compose(source, tmp_path / "run", settings)
    assert not (tmp_path / "run").exists()
    assert not list(tmp_path.glob(".wcs-render-*"))
    db = ledger(settings, fake_engine[0])
    assert db.batch(tmp_path / "run") is None and db.graph() == ([], [])
    db.close()


@pytest.mark.parametrize(
    "phase", ["preparing", "staged", "prepared", "published", "reserved"]
)
def test_interrupt_recovery_and_other_batch_claims(
    tmp_path, settings, fake_engine, batch_factory, phase
):
    source = batch_factory()

    def interrupt(current):
        if current == phase:
            raise SystemExit("simulated interruption")

    with pytest.raises(SystemExit):
        module.render_compose(source, tmp_path / "run", settings, checkpoint=interrupt)
    db = ledger(settings, fake_engine[0])
    frozen = db.graph(tmp_path / "run")
    state = db.batch(tmp_path / "run")["phase"]
    db.close()
    assert frozen[0]
    other = module.render_compose(source, tmp_path / "other", settings)
    assert {r["key"] for r in other["resources"] if r["kind"] == "subnet"}.isdisjoint(
        {r["key"] for r in frozen[0] if r["kind"] == "subnet"}
    )
    data = module.render_compose(source, tmp_path / "run", settings)
    assert data["reused"] == (state in ("prepared", "reserved"))
    if state in ("prepared", "reserved"):
        assert {r["key"] for r in data["resources"]} == {r["key"] for r in frozen[0]}
    db = ledger(settings, fake_engine[0])
    assert db.batch(tmp_path / "run")["phase"] == "reserved"
    db.close()


def test_unknown_prepared_files_preserve_claims(
    tmp_path, settings, fake_engine, batch_factory
):
    source = batch_factory()

    def interrupt(phase):
        if phase == "prepared":
            raise SystemExit()

    with pytest.raises(SystemExit):
        module.render_compose(source, tmp_path / "run", settings, checkpoint=interrupt)
    db = ledger(settings, fake_engine[0])
    batch = db.batch(tmp_path / "run")
    before = db.graph()
    db.close()
    Path(batch["stage"], "alpha.compose.yaml").write_text("tampered")
    with pytest.raises(ResourceError) as exc:
        module.render_compose(source, tmp_path / "run", settings)
    assert exc.value.code == "render_recovery_required"
    db = ledger(settings, fake_engine[0])
    assert db.graph() == before
    db.close()


def test_io_failure_scoped_cleanup(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch
):
    source = batch_factory()
    foreign = tmp_path / ".wcs-render-unrelated"
    foreign.mkdir()
    (foreign / "keep").write_text("keep")

    def fail(*args):
        raise OSError("write failed")

    monkeypatch.setattr(module, "_write", fail)
    with pytest.raises(ResourceError):
        module.render_compose(source, tmp_path / "run", settings)
    assert (foreign / "keep").read_text() == "keep"
    assert not (tmp_path / "run").exists()
    db = ledger(settings, fake_engine[0])
    assert not db.graph()[0]
    db.close()


def test_fixed_volume_conflict_read_only_bind_and_same_project_mounts(
    tmp_path, settings, fake_engine, batch_factory
):
    m = simple_model()
    m["volumes"] = {"state": {"name": "literal-state"}}
    m["services"]["worker"]["volumes"] = [
        {"type": "volume", "source": "state", "target": "/data"}
    ]
    source = batch_factory({"p": m})
    module.render_compose(source, tmp_path / "first", settings)
    with pytest.raises(ResourceError) as exc:
        module.render_compose(source, tmp_path / "second", settings)
    assert exc.value.conflict
    db = ledger(settings, fake_engine[0])
    assert db.batch(tmp_path / "second") is None
    db.close()
    module.release_compose(tmp_path / "first", settings)
    a, b = simple_model(), simple_model()
    shared = tmp_path / "shared"
    shared.mkdir()
    child = shared / "child"
    child.mkdir()
    a["services"]["worker"]["volumes"] = [
        {"type": "bind", "source": str(shared), "target": "/data", "read_only": True}
    ]
    b["services"]["worker"]["volumes"] = [
        {"type": "bind", "source": str(child), "target": "/data", "read_only": True}
    ]
    src = batch_factory({"a": a, "b": b}, "read-only")
    module.render_compose(src, tmp_path / "ro", settings)
    b["services"]["worker"]["volumes"][0]["read_only"] = False
    src = batch_factory({"a": a, "b": b}, "write")
    with pytest.raises(ResourceError) as exc:
        module.render_compose(src, tmp_path / "rw", settings)
    assert exc.value.conflict
    module.release_compose(tmp_path / "ro", settings)
    m["services"]["second"] = {
        "image": "busybox:1.36",
        "network_mode": "none",
        "volumes": [{"type": "volume", "source": "state", "target": "/data"}],
    }
    src = batch_factory({"p": m}, "same-project")
    module.render_compose(src, tmp_path / "same", settings)


def test_cli_alias_errors_preflight_and_single_outputs(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "\n".join(k + "=" + v for k, v in settings.values.items())
    )
    source = batch_factory()
    for option, name in [("--destination", "a"), ("-dest", "b")]:
        assert (
            main(
                [
                    "compose",
                    "render",
                    str(source),
                    option,
                    name,
                    "-o",
                    "human",
                    "-o",
                    f"json={name}.json",
                ]
            )
            == 0
        )
        assert "Reserved:" in capsys.readouterr().out
        doc = json.loads((tmp_path / (name + ".json")).read_text())
        assert doc["command"] == "compose.render"
    assert (
        main(
            [
                "compose",
                "render",
                str(source),
                "-dest",
                "never",
                "-o",
                "json=missing/result.json",
            ]
        )
        == 1
    )
    capsys.readouterr()
    db = ledger(settings, fake_engine[0])
    assert db.batch(tmp_path / "never") is None
    db.close()
    assert main(["compose", "render", str(source), "-o", "json"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"
    assert main(["compose", "render", str(source), "-dest", "a", "-o", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["reused"]


def test_render_output_failure_does_not_allocate_twice(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch, capsys
):
    from wcs_cli import output

    source = batch_factory()
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "\n".join(k + "=" + v for k, v in settings.values.items())
    )
    calls = []
    original_allocate = module.allocate

    def count(*args, **kwargs):
        calls.append(True)
        return original_allocate(*args, **kwargs)

    monkeypatch.setattr(module, "allocate", count)
    original_replace = output.os.replace

    def fail(source, destination):
        if str(source).endswith(".tmp"):
            raise OSError("late output delivery failure")
        return original_replace(source, destination)

    monkeypatch.setattr(output.os, "replace", fail)
    assert (
        main(
            [
                "compose",
                "render",
                str(source),
                "-dest",
                "run",
                "-o",
                "human",
                "-o",
                "json=result.json",
            ]
        )
        == 1
    )
    capsys.readouterr()
    monkeypatch.setattr(output.os, "replace", original_replace)
    assert main(["compose", "render", str(source), "-dest", "run", "-o", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["reused"]
    assert len(calls) == 1


def test_remote_daemon_and_existing_empty_database(tmp_path, settings, fake_engine):
    client, _ = fake_engine
    client.api.base_url = "http://remote:2375"
    with pytest.raises(ResourceError) as exc:
        local_identity(client)
    assert exc.value.code == "local_daemon_required"
    client.api.base_url = "http+docker://localhost"
    state = settings.path("WCS_RESOURCE_STATE_DIR")
    state.mkdir()
    (state / "ledger.sqlite3").touch()
    with pytest.raises(ResourceError) as exc:
        ledger(settings, client)
    assert exc.value.code == "ledger_schema_mismatch"
    assert (state / "ledger.sqlite3").exists()


def test_images_missing_digest_and_ownership_label(
    tmp_path, settings, fake_engine, batch_factory
):
    client, _ = fake_engine
    source = batch_factory()
    client.images.get.side_effect = RuntimeError("image missing")
    with pytest.raises(ResourceError) as exc:
        module.render_compose(source, tmp_path / "run", settings)
    assert exc.value.code == "image_unavailable"
    assert exc.value.data is None
    client.images.get.side_effect = ImageNotFound("No such image")
    with pytest.raises(ResourceError) as exc:
        module.render_compose(source, tmp_path / "run", settings)
    assert exc.value.code == "image_unavailable"
    assert exc.value.data["missing_image"] == client.images.get.call_args.args[0]
    assert not (tmp_path / "run").exists()
    client.images.get.side_effect = None
    client.images.get.return_value.attrs["RepoDigests"] = ["busybox@sha256:" + "a" * 64]
    module.render_compose(source, tmp_path / "run", settings)
    assert "busybox@sha256:" in (tmp_path / "run/zeta.compose.yaml").read_text()
    m = simple_model()
    m["services"]["worker"]["labels"] = {"io.webclonesuite.render.workspace": "foreign"}
    with pytest.raises(ResourceError) as exc:
        module.render_compose(
            batch_factory({"p": m}, "foreign-input"), tmp_path / "foreign", settings
        )
    assert exc.value.code == "ownership_mismatch"


def test_fixed_values_precede_auto_and_collision_preserves_other_batch(
    tmp_path, settings, fake_engine, batch_factory
):
    a, b = simple_model(), simple_model()
    b["services"]["worker"]["ports"][0]["published"] = "20000"
    b["networks"]["net"]["ipam"]["config"][0].update(subnet="10.240.0.0/29")
    source = batch_factory({"zeta": a, "alpha": b})
    result = module.render_compose(source, tmp_path / "first", settings)
    assert result["assignments"]["zeta#/services/worker/ports/0/published"] == "20001"
    assert (
        result["assignments"]["zeta#/networks/net/ipam/config/0/subnet"]
        == "10.240.0.8/29"
    )
    ledger_before = ledger(settings, fake_engine[0])
    before = ledger_before.graph()
    ledger_before.close()
    with pytest.raises(ResourceError) as exc:
        module.render_compose(source, tmp_path / "second", settings)
    assert exc.value.code == "resource_conflict"
    ledger_after = ledger(settings, fake_engine[0])
    assert ledger_after.graph() == before
    ledger_after.close()


def test_generated_name_collision(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch
):
    from wcs_resource_manager import allocation

    monkeypatch.setattr(allocation, "project_name", lambda *args: "wcs-collision")
    with pytest.raises(ResourceError, match="collision"):
        module.render_compose(batch_factory(), tmp_path / "run", settings)
    assert not (tmp_path / "run").exists()


def test_cli_fixed_conflict_status(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch, capsys
):
    m = simple_model()
    m["services"]["worker"]["ports"][0]["published"] = "20000"
    source = batch_factory({"p": m})
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "\n".join(k + "=" + v for k, v in settings.values.items())
    )
    assert main(["compose", "render", str(source), "-dest", "first", "-o", "json"]) == 0
    capsys.readouterr()
    assert (
        main(["compose", "render", str(source), "-dest", "second", "-o", "json"]) == 3
    )
    doc = json.loads(capsys.readouterr().out)
    assert doc["status"] == "conflict" and doc["data"]["conflicts"]


def test_cross_batch_generated_collision_detected(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch
):
    from wcs_resource_manager import allocation

    monkeypatch.setattr(allocation, "project_name", lambda *args: "wcs-collision")
    m = {"services": {"worker": {"image": "busybox:1.36", "network_mode": "none"}}}
    source = batch_factory({"p": m})
    module.render_compose(source, tmp_path / "first", settings)
    with pytest.raises(ResourceError) as exc:
        module.render_compose(source, tmp_path / "second", settings)
    assert exc.value.conflict


def test_forward_read_only_auto_bind_reference(
    tmp_path, settings, fake_engine, batch_factory
):
    a, b = simple_model(), simple_model()
    b["services"]["worker"]["volumes"] = [
        {"type": "bind", "source": "{{ auto }}", "target": "/assets", "read_only": True}
    ]
    a["services"]["worker"]["volumes"] = [
        {
            "type": "bind",
            "source": "{{ ref:zeta#/services/worker/volumes/0/source }}",
            "target": "/shared-assets",
            "read_only": True,
        }
    ]
    result = module.render_compose(
        batch_factory({"alpha": a, "zeta": b}), tmp_path / "run", settings
    )
    assert result["assignments"]["zeta#/services/worker/volumes/0/source"].startswith(
        str(tmp_path / "run/data/zeta/worker")
    )
    binds = [r for r in result["resources"] if r["kind"] == "bind_path"]
    assert len(binds) == 1 and Path(binds[0]["key"]).is_dir()
