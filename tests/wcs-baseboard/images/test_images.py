from unittest.mock import Mock

import pytest
from wcs_cli import SettingsError
from wcs_baseboard import images
from wcs_baseboard.cli import parser


def test_layout_and_ambiguous_tags():
    rows = {}
    images.register(rows, "wcs/infra:1.0", None)
    images.register(rows, "wcs/output/site/run:latest", "wcs/output")
    assert images.destinations(rows) == {
        "wcs/infra:1.0": "wcs/infra:1.0",
        "wcs/output/site/run:latest": "wcs/output:site-run",
    }
    images.register(rows, "wcs/output/site-run:latest", "wcs/output")
    with pytest.raises(SettingsError, match="both map"):
        images.destinations(rows)


def test_partial_push_pins_only_published_digest(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    engine = Mock()
    monkeypatch.setattr(images, "docker_connection", lambda: engine)
    api = engine.client.return_value.api
    api.inspect_image.return_value = {"Id": "local-id"}
    digest = "sha256:" + "a" * 64
    api.push.side_effect = [
        iter([{"aux": {"Digest": digest}}]),
        iter([{"errorDetail": {"message": "denied"}}]),
    ]

    def run(*args):
        return images.execute(parser().parse_args(["image", *args]))

    run("set-registry", "ghcr.io/NJUNLP/")
    assert not engine.client.called
    run("tag", "alpha", "beta")
    with pytest.raises(SettingsError, match="beta:latest.*denied"):
        run("push")
    state = images.load_manifest(tmp_path / "images.yaml", False)
    assert state == {"registry": "ghcr.io/njunlp",
                     "images": {"alpha:latest": {"digest": digest}, "beta:latest": {}}}
    api.pull.return_value = iter([{"error": "digest missing"}])
    api.tag.reset_mock()
    with pytest.raises(SettingsError, match="digest missing"):
        run("pull", "alpha")
    api.pull.assert_called_once_with("ghcr.io/njunlp/alpha", tag=digest, stream=True, decode=True)
    api.tag.assert_not_called()


def test_unpinned_pull_and_distribution_digest():
    api = Mock()
    api.inspect_image.return_value = {"Id": "id"}
    api.pull.return_value = iter([])
    images.pull(api, "ghcr.io/org/tool:v1", "tool:local", None)
    api.pull.assert_called_once_with("ghcr.io/org/tool", tag="v1", stream=True, decode=True)
    api.tag.assert_called_once_with("id", "tool", tag="local")
    api.push.return_value = iter([])
    api.inspect_distribution.return_value = {"Descriptor": {"digest": "sha256:" + "f" * 64}}
    assert images.push(api, "ghcr.io/org/tool:v1") == "sha256:" + "f" * 64


def test_publish_resumes_and_reads_multiple_files(tmp_path, monkeypatch):
    import json
    from docker.errors import ImageNotFound

    monkeypatch.chdir(tmp_path)
    engine = Mock()
    monkeypatch.setattr(images, "docker_connection", lambda: engine)
    api = engine.client.return_value.api
    first = "sha256:" + "1" * 64
    second = "sha256:" + "2" * 64
    local = {"alpha:latest": "id-a", "beta:latest": "id-b"}
    def inspect(ref):
        if ref not in local and ref not in local.values():
            raise ImageNotFound(ref)
        return {"Id": local.get(ref, ref)}

    api.inspect_image.side_effect = inspect
    api.tag.side_effect = lambda image, repo, tag: local.update({f"{repo}:{tag}": image})
    api.push.side_effect = [iter([{"aux": {"Digest": first}}]), iter([{"error": "interrupted"}]),
                            iter([{"aux": {"Digest": second}}])]

    def run(*args):
        return images.execute(parser().parse_args(["image", *args]))

    run("set-registry", "ghcr.io/NJUNLP")
    batch = ("publish", "alpha", "beta", "--out", "images/infer/a.json")
    with pytest.raises(SettingsError, match="interrupted"):
        run(*batch)
    path = tmp_path / "images/infer/a.json"
    alpha = f"ghcr.io/njunlp/alpha@{first}"
    assert json.loads(path.read_text()) == {"alpha:latest": alpha}
    local[alpha] = "id-a"
    run(*batch)
    assert api.push.call_count == 3
    local[f"ghcr.io/njunlp/beta@{second}"] = "id-b"
    (tmp_path / ".env").unlink()
    api.tag.reset_mock()
    assert len(run("pull", "infer", "infer/a", "-f", str(path), "-f", str(path))["images"]) == 2
    api.tag.assert_not_called()
    api.pull.assert_not_called()


def test_external_conflicts_and_scope(tmp_path, monkeypatch):
    import json
    monkeypatch.chdir(tmp_path)
    engine = Mock()
    monkeypatch.setattr(images, "docker_connection", lambda: engine)
    directory = tmp_path / "images"
    directory.mkdir()
    (directory / "external-prefix").write_text("candidate/")
    def write(filename, alias, digest):
        (tmp_path / filename).write_text(json.dumps({alias: "ghcr.io/test/images@sha256:" + digest * 64}))

    def run(*args):
        return images.execute(parser().parse_args(["image", "pull", *args]))

    write("bad.json", "runner:latest", "a")
    with pytest.raises(SettingsError, match="external image"):
        run("-f", "bad.json")
    write("a.json", "candidate/a:latest", "a")
    write("b.json", "candidate/a:latest", "b")
    with pytest.raises(SettingsError, match="Conflicting"):
        run("-f", "a.json", "-f", "b.json")
    with pytest.raises(SettingsError, match="expected local"):
        write("bad.json", "candidate/a:latest", "x")
        run("-f", "bad.json")
    assert not engine.client.called
    api = engine.client.return_value.api
    api.inspect_image.side_effect = [{"Id": "new"}, {"Id": "previous"}]
    with pytest.raises(SettingsError, match="replace existing"):
        run("-f", "a.json")
    api.pull.assert_not_called()
    api.tag.assert_not_called()


def test_default_pull_uses_entire_catalog_only(tmp_path, monkeypatch):
    import json

    monkeypatch.chdir(tmp_path)
    engine = Mock()
    monkeypatch.setattr(images, "docker_connection", lambda: engine)
    api = engine.client.return_value.api
    api.inspect_image.return_value = {"Id": "cached"}
    shared = {"common:v1": "ghcr.io/org/common@sha256:" + "1" * 64}
    candidate = {"candidate/a:latest": "ghcr.io/org/infer@sha256:" + "2" * 64}
    external = {"candidate/b:latest": "ghcr.io/org/infer@sha256:" + "3" * 64}
    catalog = tmp_path / "images"
    (catalog / "infer" / "site").mkdir(parents=True)
    (catalog / "external-prefix").write_text("candidate/")
    (catalog / "shared.json").write_text(json.dumps(shared))
    (catalog / "infer/site/a.json").write_text(json.dumps({**candidate, **shared}))
    (tmp_path / "submission.json").write_text(json.dumps(external))
    (tmp_path / "images.yaml").write_text("registry: ghcr.io/org\nimages:\n  old:v1: {}\n")

    def run(*args):
        parsed = parser().parse_args(["image", "pull", *args])
        return [i["local"] for i in images.execute(parsed)["images"]]

    assert run() == ["candidate/a:latest", "common:v1"]
    assert run("shared") == ["common:v1"]
    assert run("-f", "submission.json") == ["candidate/b:latest"]
    assert run("shared", "-f", "submission.json") == ["common:v1", "candidate/b:latest"]
    api.pull.assert_not_called()
    api.pull.return_value = iter([])
    assert run("-f", "images.yaml") == ["old:v1"]


@pytest.mark.parametrize("options,limit", [([], 16), (["--parallel", "2"], 2), (["--parallel", "1"], 1)])
def test_pull_concurrency(tmp_path, monkeypatch, options, limit):
    import json
    from threading import Barrier, Lock
    from docker.errors import ImageNotFound
    from wcs_baseboard.cli import main

    monkeypatch.chdir(tmp_path)
    pins = {f"tool-{i}:1": f"ghcr.io/test/tool-{i}@sha256:{i:064x}" for i in range(32)}
    (tmp_path / "images").mkdir()
    (tmp_path / "images/tools.json").write_text(json.dumps(pins))
    engine = Mock()
    monkeypatch.setattr(images, "docker_connection", lambda: engine)
    api = engine.client.return_value.api
    ready = Barrier(limit, timeout=5)
    lock = Lock()
    active = peak = 0
    local = {}

    def inspect(ref):
        if ref not in local:
            raise ImageNotFound(ref)
        return {"Id": local[ref]}

    def download(repo, tag, **kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(active, peak)
        ready.wait()
        local[f"{repo}@{tag}"] = tag
        with lock:
            active -= 1
        yield {"status": "Pull complete"}

    api.inspect_image.side_effect = inspect
    api.pull.side_effect = download
    api.tag.side_effect = lambda image, repo, tag: local.update({f"{repo}:{tag}": image})
    args = ["image", "pull", *options, "-o", "human", "-o", "json=result.json", "-o", "event=events.jsonl"]
    assert main(args) == 0
    assert peak == limit
    assert {name: local[name] for name in pins} == {k: v.split("@")[1] for k, v in pins.items()}
    result = json.loads((tmp_path / "result.json").read_text())
    assert [row["local"] for row in result["data"]["images"]] == list(pins)
    events = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text().splitlines()]
    assert {e["data"]["local"] for e in events if e["type"] == "wcs.command.progress"} == set(pins)
    assert events[-1]["data"]["result"] == result


def test_pull_failure_keeps_other_images(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "release.yaml").write_text(
        "registry: ghcr.io/org\nimages:\n  first:1: {}\n  second:1: {}\n  third:1: {}\n"
    )
    engine = Mock()
    monkeypatch.setattr(images, "docker_connection", lambda: engine)
    api = engine.client.return_value.api
    api.inspect_image.return_value = {"Id": "third"}
    api.pull.side_effect = lambda repo, **kw: iter([] if repo.endswith("third") else [{"error": "denied"}])
    args = ["image", "pull", "-f", "release.yaml", "--parallel"]
    with pytest.raises(SettingsError, match="positive"):
        images.execute(parser().parse_args([*args, "0"]))
    assert not engine.client.called
    with pytest.raises(SettingsError) as exc:
        images.execute(parser().parse_args([*args, "2"]))
    assert "first:1" in str(exc.value) and "second:1" in str(exc.value)
    api.tag.assert_called_once_with("third", "third", tag="1")
