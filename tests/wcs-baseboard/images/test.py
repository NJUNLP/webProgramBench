#!/usr/bin/env python3
"""Round trip two disposable images through a loopback Distribution registry."""
from contextlib import closing, contextmanager
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import time
from urllib.request import urlopen
from uuid import uuid4

from ruamel.yaml import YAML
from wcs_cli.docker import docker_connection

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import available_local_port, cli, describe


@contextmanager
def registry(work):
    port = available_local_port()
    addr = f"127.0.0.1:{port}"
    config = work / "registry.yaml"
    YAML().dump({"version": "0.1", "storage": {"filesystem": {"rootdirectory": str(work / "store")}},
                 "http": {"addr": addr}}, config)
    with (work / "registry.log").open("w") as log:
        process = subprocess.Popen(["docker-registry", "serve", str(config)], stdout=log, stderr=log)
        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError(f"Registry stopped, see {log.name}")
                try:
                    with urlopen(f"http://{addr}/v2/", timeout=1) as response:
                        assert response.status == 200
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError(f"Registry unavailable, see {log.name}")
            yield addr
        finally:
            process.terminate()
            process.wait(timeout=10)


def example(api, repo):
    data = BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        info = tarfile.TarInfo("sample")
        payload = repo.encode()
        info.size = len(payload)
        archive.addfile(info, BytesIO(payload))
    api.import_image_from_data(data.getvalue(), repository=repo, tag="latest")
    return api.inspect_image(repo + ":latest")["Id"]


def main():
    describe(SCENE, "独立回环 Registry 验证镜像重打标、推送、摘要锁定、选择拉取和恢复原名。")
    work = SCENE / "output" / uuid4().hex
    work.mkdir(parents=True)
    manifest = work / "release.yaml"
    def run(label, action, *args, expected=0):
        return cli(SCENE, "wcs_baseboard", ["image", action, "-f", str(manifest), *args],
                   label, expected, cwd=work)["data"]

    with closing(docker_connection().client()) as engine, registry(work) as addr:
        api = engine.api
        prefix = addr + "/example"
        repo = "wcs-baseboard-test/" + work.name
        first, second = repo + "/a", repo + "/b"
        remote = prefix + "/" + repo
        (work / "cleanup.json").write_text(json.dumps([first, second, remote + ":a", remote + ":b",
                                                      prefix + "/" + first + ":latest"]))
        ids = [example(api, name) for name in (first, second)]
        assert run("init", "set-registry", prefix)["registry"] == prefix
        run("plain", "tag", first)
        assert api.inspect_image(prefix + "/" + first + ":latest")["Id"] == ids[0]
        run("group", "tag", "--repository", repo, first, second + ":latest")
        assert api.inspect_image(first + ":latest")["Id"] == api.inspect_image(remote + ":a")["Id"]
        run("unknown", "push", repo + "/missing", expected=1)
        published = run("publish", "push")["images"]
        assert [i["remote"] for i in published] == [remote + ":a", remote + ":b"]
        data = YAML(typ="safe").load(manifest)
        for i in published:
            assert data["images"][i["local"]]["digest"] == i["digest"]
            assert i["digest"] == api.inspect_distribution(i["remote"])["Descriptor"]["digest"]
        # Simulate a publisher moving the remote tag after the release.
        api.tag(ids[1], remote, tag="a")
        list(api.push(remote, tag="a", stream=True, decode=True))
        assert api.inspect_distribution(remote + ":a")["Descriptor"]["digest"] == published[1]["digest"]
        for name in (first, second):
            api.remove_image(name + ":latest")
        assert len(run("selected", "pull", first)["images"]) == 1
        assert api.inspect_image(first + ":latest")["Id"] == ids[0]
        assert not api.images(filters={"reference": second + ":latest"})
        assert len(run("all", "pull")["images"]) == 2
        assert [api.inspect_image(name + ":latest")["Id"] for name in (first, second)] == ids
        pinned = manifest.read_bytes()

        def command(label, *args):
            return cli(SCENE, "wcs_baseboard", ["image", *args], label, 0, cwd=work)["data"]

        (work / ".env").write_text("OTHER=test\n")
        command("registry", "set-registry", prefix)
        assert "OTHER=test" in (work / ".env").read_text()
        catalog = work / "images/infer/tool.json"
        submission = work / "submission.json"
        for label, image, path in (("official", first, catalog), ("submission", second, submission)):
            command(label, "publish", image, "--repository", repo, "--out", str(path))
            ref = json.loads(path.read_text())[image + ":latest"]
            assert ref == remote + "@" + api.inspect_distribution(remote + ":" + image[-1])["Descriptor"]["digest"]
        (work / ".env").unlink()
        for name, tag in ((first, "a"), (second, "b")):
            api.remove_image(name + ":latest")
            api.remove_image(remote + ":" + tag)
        assert len(command("combined", "pull", "--parallel", "2", "infer", "-f", str(submission))["images"]) == 2
        assert [api.inspect_image(name + ":latest")["Id"] for name in (first, second)] == ids
    # No registry and no .env. The local digest is sufficient to restore an alias.
    with closing(docker_connection().client()) as engine:
        engine.api.remove_image(first + ":latest")
        default = command("cached", "pull")
        assert [i["local"] for i in default["images"]] == [first + ":latest"]
        assert engine.api.inspect_image(first + ":latest")["Id"] == ids[0]
    run("offline", "push", first, expected=1)
    assert manifest.read_bytes() == pinned
    print("Registry stopped. Run reset.py to remove the scenario's local image tags and files.")


if __name__ == "__main__":
    main()
