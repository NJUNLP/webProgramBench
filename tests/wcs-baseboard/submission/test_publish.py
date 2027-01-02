from argparse import Namespace
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path
import os
import sys
from unittest.mock import Mock

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from wcs_baseboard import evaluations, images, selection, submission, wizard
from wcs_baseboard.evidence import read

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures_submission import example, save


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tags = {}
    bundles = defaultdict(list)

    def create(site="demo", *, version=1, flags=(True, True, True), imported=False):
        if version == 1:
            folder = example(tmp_path, site, imported=imported)
        else:
            import shutil
            folder = tmp_path / "workspace/tasks/example/output/evaluations" / ("eval-" + site)
            shutil.copytree(str(folder) + "1", folder)
        path = folder.with_name(folder.name + str(version))
        folder.rename(path)
        for name in ("plan.json", "result.json"):
            data = read(path / name)
            data["run_id"] = path.name
            image = data["image"]
            if not imported:
                source = tmp_path / "workspace" / site / ("infer-" + str(version))
                image["directory"] = str(source)
                root = source / "artifacts/inference"
                save(root / "result.json", {"include_live_reference": flags[2]})
                (root / "task-inputs").mkdir(exist_ok=True)
                for field, enabled in zip(("endpoints.json", "database_schema.json"), flags):
                    if enabled:
                        save(root / "task-inputs" / field, {})
            save(path / name, data)
        os.utime(path / "result.json", (version, version))
        save(Path("images/judge") / (site + ".json"), {})
        tags[image["value"]] = image["image_id"]
        bundles[site] = [("bundle", {"publication-id": "source"})]
        return path

    monkeypatch.setattr(evaluations, "local_images", lambda: (tags, bundles))
    return create


def keyboard(keys, fn, *args):
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        pipe.send_text(keys)
        return fn(*args)


def test_twenty_sites_and_history(workspace):
    for i in range(20):
        workspace(f"site{i:02}")
    workspace("site00", version=2)
    rows, catalog, skipped = evaluations.discover()
    assert not skipped and len(rows) == 21 and len(catalog) == 20
    assert rows[0]["run"].endswith("2")
    assert rows[0]["inputs"] == (True, True, True)
    # First model, history, older run, select all.
    model, harness, selected = keyboard("\r\x1b[C\x1b[B\r\r", selection.select, rows, catalog, Console())
    assert (model, harness) == ("example", "test-agent")
    assert len(selected) == 20 and selected[0]["run"].endswith("1")
    _, _, selected = keyboard("\ra \r", selection.select, rows, catalog, Console())
    assert len(selected) == 1 and selected[0]["run"].endswith("2")


def test_discovery_filters_and_ablations(workspace):
    workspace("normal")
    workspace("normal", version=2, flags=(False, True, False))
    workspace("import", imported=True)
    workspace("partial")
    workspace("replaced")
    tags, bundles = evaluations.local_images()
    bundles["partial"][0][1]["missing"] = "other"
    tags["wcs/infer-result/replaced/candidate:latest"] = "changed"
    folder = workspace("deleted")
    save(folder / "removed-groups.json", {"group-1": True})
    rows, catalog, skipped = evaluations.discover()
    assert len(skipped) == 3 and len(rows) == 3
    assert rows[0]["inputs"] is None
    assert rows[1]["inputs"] == (False, True, False)
    model, harness, selected = keyboard("\x1b[B\r\x1b[B\r\r", selection.select, rows, catalog, Console())
    assert len(selected) == 1 and selected[0]["inputs"] == (True, True, True)


def test_publish_resume_after_hf_commit(workspace, monkeypatch, tmp_path):
    for i in range(20):
        workspace(f"site{i:02}")
    rows, _, _ = evaluations.discover()
    assert len(rows) == 20
    plan = dict(model="example", harness="test-agent", rows=rows, registry="ghcr.io/example",
                dataset="example/demo", output=str(tmp_path / "pr"))
    work = tmp_path / "pending"
    work.mkdir()
    args = Namespace(global_outputs=[], local_outputs=["json"])
    import huggingface_hub as hf
    api = Mock()
    api.create_commit.return_value.oid = "a" * 40
    api.dataset_info.side_effect = OSError("simulated interruption")
    monkeypatch.setattr(hf, "get_token", lambda: "example-token")
    monkeypatch.setattr(hf, "HfApi", lambda token: api)
    def upload(args, **kwargs):
        pins = {}
        for row in rows:
            pins.update(read(tmp_path / (row["site"] + ".json")))
        assert set(args.images) == pins.keys()
        save(args.out, pins)
    publish = Mock(side_effect=upload)
    monkeypatch.setattr(images, "publish", publish)
    with pytest.raises(OSError, match="interruption"):
        wizard.publish_plan(plan, work, args, Console())
    assert not Path(plan["output"]).exists()
    saved = read(work / "plan.json")
    assert saved["revision"] == "a" * 40
    api.dataset_info.side_effect = None
    from huggingface_hub.utils.sha import git_hash
    api.dataset_info.return_value = Namespace(sha=saved["revision"], siblings=[
        Namespace(rfilename=p.relative_to(work / "dataset").as_posix(), size=p.stat().st_size,
                  blob_id=git_hash(p.read_bytes()), lfs=None)
        for p in (work / "dataset").rglob("*") if p.is_file()])
    download = Mock(side_effect=AssertionError("Publication should verify local archives"))
    monkeypatch.setattr(submission, "download", download)
    from wcs_baseboard import snapshot
    def package(site, row):
        root = tmp_path / "workspace" / site / "judge/workspace/evaluations/selected/package"
        return nullcontext({"publication-id": root})
    monkeypatch.setattr(snapshot, "bundle", package)
    result = wizard.publish_plan(saved, work, args, Console())
    assert result["revision"] == "a" * 40
    assert set(p.name for p in Path(plan["output"]).iterdir()) == {"images.json", "submission.json"}
    assert len(read(Path(plan["output"]) / "images.json")) == len(result["websites"]) == 20
    api.create_commit.assert_called_once()
    api.hf_hub_download.assert_not_called()
    download.assert_not_called()
    assert len(api.create_commit.call_args.kwargs["operations"]) == 22
    publish.assert_called_once()


def test_retag_before_publish(tmp_path, monkeypatch):
    engine = Mock()
    engine.api.inspect_image.return_value = {"Id": "changed"}
    monkeypatch.setattr(images, "docker_connection", lambda: Namespace(client=lambda: engine))
    tag = "wcs/infer-result/demo/example:latest"
    with pytest.raises(ValueError, match="changed"):
        images.publish(Namespace(images=[tag], out=tmp_path / "pins.json", repository="wcs/infer-result"),
                       registry="ghcr.io/example", expected_ids={tag: "original"})
    engine.api.tag.assert_not_called()
    engine.api.push.assert_not_called()


def test_extra_sites_require_explicit_selection(workspace):
    workspace("listed")
    workspace("outside")
    rows, _, _ = evaluations.discover()
    _, _, selected = keyboard("\r\r", selection.select, rows, {"listed"}, Console())
    assert [row["site"] for row in selected] == ["listed"]


def test_decline_never_publishes(workspace, monkeypatch, tmp_path):
    workspace()
    monkeypatch.setattr(selection, "registry_default", lambda: "ghcr.io/demo")
    monkeypatch.setattr(wizard, "get_token", lambda: "example-token")
    monkeypatch.setattr(wizard, "HfApi", lambda token: Namespace(whoami=lambda: {"name": "example"}))
    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: True))
    monkeypatch.setattr(sys, "stderr", Mock(isatty=lambda: True))
    monkeypatch.setattr(wizard, "create_output", lambda **kw: DummyOutput())
    publish = Mock()
    monkeypatch.setattr(wizard, "publish_plan", publish)
    with pytest.raises(KeyboardInterrupt):
        keyboard("\r" * 6 + "n\r", wizard.publish, Namespace())
    publish.assert_not_called()
    assert not (tmp_path / "workspace/.submissions").exists()
    assert not (tmp_path / "submissions").exists()

def test_registry_does_not_guess_from_hf_username(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = Mock()
    monkeypatch.setattr(selection.auth, "load_config", lambda: config)
    config.resolve_authconfig.return_value = {}
    assert selection.registry_default() == "ghcr.io/"
    config.resolve_authconfig.return_value = {"Username": "DockerUser"}
    assert selection.registry_default() == "ghcr.io/dockeruser"
    Path(".env").write_text("WCS_IMAGE_REGISTRY=ghcr.io/research-team\n")
    assert selection.registry_default() == "ghcr.io/research-team"
