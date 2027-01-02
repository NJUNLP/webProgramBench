from contextlib import nullcontext
import json
from pathlib import Path
import sys
import tarfile
from types import SimpleNamespace

import pytest
import zstandard
from wcs_cli import SettingsError
from wcs_baseboard import evidence, submission, snapshot
from wcs_baseboard.cli import execute, parser

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures_submission import example, save


def run(*args):
    return execute(parser().parse_args(["submission", *map(str, args)]))[0]["data"]


def extract_files(path):
    with path.open("rb") as raw, zstandard.ZstdDecompressor().stream_reader(raw) as stream, \
            tarfile.open(mode="r|", fileobj=stream) as tar:
        return {item.name: tar.extractfile(item).read() for item in tar}


@pytest.fixture(autouse=True)
def local_bundle(monkeypatch, tmp_path):
    def package(site, row):
        root = tmp_path / "workspace" / site / "judge/workspace/evaluations/selected/package"
        return nullcontext({"publication-id": root})
    monkeypatch.setattr(snapshot, "bundle", package)


def test_export_scope_and_tampering(tmp_path):
    folder = example(tmp_path)
    out = tmp_path / "dataset"
    run("export", folder / "result.json", "--out", out)
    row = evidence.read(out / "results.json")["websites"]["demo"]
    archive = out / "demo/group-1.tar.zst"
    files = extract_files(archive)
    tree = json.loads(files["tree.json"])
    assert len([v for v in files.values() if v == b"example"]) == 1
    assert not any(b'"private": true' in content for content in files.values())
    assert not any(b'"schema_version": 2' in data for key, data in files.items() if key != "tree.json")
    assert row["runner"]["value"] == "example-bundle"
    dest = tmp_path / "recovered"
    assert run("restore", out, "--out", dest)["websites"]["demo"]["perfect"] == 1
    root = dest / "demo/judge/workspace/evaluations/selected"
    assert evidence.read(root / "package/source.json") == {"private": True}
    assert (root / "output/workspace/empty").is_dir()
    assert (root / "output/workspace/duplicate").read_bytes() == b"example"
    assert evidence.read(root / "config.yaml")["database"]["password"] == "example-only"
    assert evidence.read(root / "output/nodes/E000001/opencode.json") == {"mcp": {}}
    assert (root / "output/nodes/E000001/.opencode/agents/executor.md").is_file()
    assert (dest / "demo/judge/mail.compose.yaml").is_file()
    assert not any(b'"excluded":' in content for content in files.values())
    assert not any("__pycache__" in name for name in tree["directories"])
    assert not (root / "output/nodes/E000001/symlink").exists()
    assert (root / "output/nodes/E000001/authentication/agent/opencode.events.jsonl").is_file()
    assert (dest / "task-logs/demo/judge/selected-branch/stdout.log").read_text() == "selected-branch"
    assert "other/stdout.log" not in tree["logs"]
    with pytest.raises(SettingsError, match="empty output"):
        run("export", folder, "--out", out)
    archive.write_bytes(b"changed")
    with pytest.raises(SettingsError, match="SHA-256"):
        run("restore", out, "--out", tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


def test_multiple_sites_and_startup_failure(tmp_path):
    out = tmp_path / "dataset"
    result = run("export", example(tmp_path), example(tmp_path, "second", startup=True), "--out", out)
    assert result["websites"]["second"] == {"perfect": 0, "total": 2, "groups": 1}
    dest = tmp_path / "recovered"
    assert run("restore", out, "--out", dest)["websites"] == result["websites"]
    assert (dest / "second/judge/workspace/evaluations/selected/startup.log").read_bytes() == b"failed probe"


@pytest.mark.parametrize("case", ["golden", "failed", "deleted", "publication", "score", "nodes"])
def test_ineligible_or_corrupt(tmp_path, case):
    folder = example(tmp_path)
    report = evidence.read(folder / "result.json")
    if case == "deleted":
        save(folder / "removed-groups.json", {"group-1": "deleted"})
    if case == "failed":
        report["groups"][0]["state"] = "failed"
    if case == "golden":
        report["target"] = "golden"
    if case == "publication":
        plan = evidence.read(folder / "plan.json")
        plan["groups"][0]["identity"] = "wrong"
        save(folder / "plan.json", plan)
    if case == "score":
        report["score"]["task_score"]["perfect"] = 2
    if case == "nodes":
        root = Path(report["groups"][0]["result"]).parent
        save(root / "output/nodes/E000001/testsuite_result.json", {"status": "error"})
    save(folder / "result.json", report)
    with pytest.raises(SettingsError):
        run("export", folder, "--out", tmp_path / "dataset")
    assert not (tmp_path / "dataset").exists()


def test_imported_image_and_missing_upload(tmp_path, monkeypatch):
    from huggingface_hub import HfApi

    dataset = tmp_path / "dataset"
    run("export", example(tmp_path, imported=True), "--out", dataset)
    info = SimpleNamespace(sha="1"*40, siblings=[])
    monkeypatch.setattr(HfApi, "dataset_info", lambda *args, **kwargs: info)
    monkeypatch.setattr(submission, "download", lambda ref, name: dataset / name)
    pr = tmp_path / "pr"
    args = ["prepare", "--dataset", "example/demo", "--out", pr, "--images", tmp_path / "demo.json"]
    with pytest.raises(SettingsError, match="incomplete HF archive"):
        run(*args)
    info.siblings = [SimpleNamespace(rfilename="demo/group-1.tar.zst", size=None)]
    with pytest.raises(SettingsError, match="--model"):
        run(*args)
    pins = evidence.read(tmp_path / "demo.json")
    save(tmp_path / "demo.json", {})
    args.extend(["--model", "other", "--harness", "mine"])
    with pytest.raises(SettingsError, match="Missing candidate"):
        run(*args)
    save(tmp_path / "demo.json", {**pins, "another:latest": next(iter(pins.values()))})
    run(*args)
    assert evidence.read(pr / "images.json") == pins
    assert run("verify", pr)["websites"]["demo"]["perfect"] == 1
    metadata = evidence.read(pr / "submission.json")
    assert metadata["evidence"]["url"].endswith("/tree/" + info.sha)
    metadata["judge_model"] = "wrong"
    save(pr / "submission.json", metadata)
    with pytest.raises(SettingsError, match="judge_model"):
        run("verify", pr)


def test_mixed_models_rejected(tmp_path):
    first = example(tmp_path)
    second = example(tmp_path, "second")
    for name in ("plan.json", "result.json"):
        report = evidence.read(second / name)
        report["image"]["model"] = "another"
        save(second / name, report)
    with pytest.raises(SettingsError, match="separate submission"):
        run("export", first, second, "--out", tmp_path / "dataset")


def test_bundle_is_selected_by_release_and_publications():
    label = json.dumps([{"identity": "expected", "package": "source/v1"}])
    engine = SimpleNamespace(api=SimpleNamespace(images=lambda **_: [
        {"Id": "new", "Labels": {snapshot.LABEL: label}},
        {"Id": "old", "Labels": {snapshot.LABEL: label}},
    ]))
    row = {"runner": {"image_id": "old"}, "groups": [{"identity": "expected"}]}
    assert snapshot.bundle_index(engine, "demo", row)[0] == "old"
    row["runner"]["image_id"] = "missing"
    with pytest.raises(ValueError, match="matching local"):
        snapshot.bundle_index(engine, "demo", row)
    row["runner"] = {}
    row["groups"].append({"identity": "other"})
    with pytest.raises(ValueError, match="publication IDs"):
        snapshot.bundle_index(engine, "demo", row)


def test_single_dataset_round_trip(tmp_path):
    folder = example(tmp_path)
    out, dest = tmp_path / "dataset", tmp_path / "restored"
    run("export", folder, "--out", out)
    run("restore", out, "--out", dest)
    experiment = tmp_path / "workspace/demo/judge"
    for original in experiment.rglob("*"):
        restored = dest / original.relative_to(tmp_path / "workspace")
        if (original.is_symlink() or original.is_relative_to(experiment / "workspace/.config")
                or "__pycache__" in original.parts or original.suffix == ".lock"):
            assert not restored.exists()
        elif original.is_file():
            assert evidence.digest(restored) == evidence.digest(original)
            assert restored.stat().st_mode == original.stat().st_mode
        else:
            assert restored.is_dir()


def test_bundle_replacement_fails_before_publish(tmp_path):
    folder = example(tmp_path)
    out = tmp_path / "dataset"
    run("export", folder, "--out", out)
    package = tmp_path / "workspace/demo/judge/workspace/evaluations/selected/package"
    save(package / "source.json", {"replacement": True})
    with pytest.raises(SettingsError, match="Published file changed"):
        run("restore", out, "--out", tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize("name", ["/etc/file", "../outside", "foo/../bar", "./name", ""])
def test_reject_unsafe_paths(name):
    with pytest.raises(ValueError):
        snapshot.relative(name)


@pytest.fixture
def push_setup(tmp_path, monkeypatch):
    from unittest.mock import Mock
    import huggingface_hub as hf

    out = tmp_path / "dataset"
    run("export", example(tmp_path), "--out", out)
    api = Mock(spec=hf.HfApi)
    monkeypatch.setattr(hf, "get_token", lambda: "test-only-token")
    monkeypatch.setattr(hf, "HfApi", lambda token: api)
    sha = "a" * 40
    api.create_commit.return_value.oid = sha
    from huggingface_hub.utils.sha import git_hash
    archive = out / "demo/group-1.tar.zst"
    api.dataset_info.return_value = SimpleNamespace(sha=sha, siblings=[
        SimpleNamespace(rfilename=name, size=(out / name).stat().st_size, lfs=None,
                        blob_id=git_hash((out / name).read_bytes()))
        for name in ("README.md", "results.json")
    ] + [
        SimpleNamespace(rfilename="demo/group-1.tar.zst", size=archive.stat().st_size,
                        lfs=SimpleNamespace(sha256=evidence.digest(archive))),
    ])
    api.hf_hub_download.return_value = out / "results.json"
    return api, out, ["push", out, "--dataset", "example/demo"]


def test_push_only_pins_upload(push_setup):
    api, out, args = push_setup
    (out / "unused").write_text("unrelated")
    result = run(*args)
    assert result["revision"] == "a" * 40
    assert result["sha256"] == evidence.digest(out / "results.json")
    api.create_repo.assert_called_once_with("example/demo", repo_type="dataset", private=True, exist_ok=True)
    operations = api.create_commit.call_args.kwargs["operations"]
    assert {op.path_in_repo for op in operations} == {"README.md", "results.json", "demo/group-1.tar.zst"}
    assert api.dataset_info.call_args.kwargs["revision"] == result["revision"]
    api.hf_hub_download.assert_not_called()
    assert not (out / "submission.json").exists()


@pytest.mark.parametrize("case", ["archive", "symlink", "missing_digest", "missing_output"])
def test_push_rejects_invalid_inputs_before_upload(tmp_path, push_setup, case):
    api, out, args = push_setup
    pins = tmp_path / "demo.json"
    if case == "archive":
        archive = out / "demo/group-1.tar.zst"
        archive.write_bytes(bytes(archive.stat().st_size))
    if case == "symlink":
        (out / "README.md").unlink()
        (out / "README.md").symlink_to(pins)
    if case == "missing_digest":
        save(pins, {})
    args.extend(["--images", pins])
    if case != "missing_output":
        args.extend(["--out", tmp_path / "pr"])
    with pytest.raises(SettingsError):
        run(*args)
    assert not api.mock_calls
    assert not (tmp_path / "pr").exists()


@pytest.mark.parametrize("case", ["lfs", "index", "revision", "size"])
def test_push_no_pr_if_remote_mismatch(tmp_path, push_setup, case):
    api, out, args = push_setup
    info = api.dataset_info.return_value
    if case == "lfs":
        info.siblings[-1].lfs.sha256 = "0" * 64
    elif case == "index":
        info.siblings[1].blob_id = "0" * 40
    elif case == "revision":
        info.sha = "b" * 40
    elif case == "size":
        info.siblings[-1].size += 1
    with pytest.raises(SettingsError, match="HF"):
        run(*args, "--images", tmp_path / "demo.json", "--out", tmp_path / "pr")
    api.create_commit.assert_called_once()
    assert not (tmp_path / "pr").exists()

def test_only_missing_digest_downloads_one_file(push_setup):
    api, out, args = push_setup
    api.dataset_info.return_value.siblings[1].blob_id = None
    result = run(*args)
    api.hf_hub_download.assert_called_once_with("example/demo", "results.json", repo_type="dataset",
                                              revision=result["revision"])
