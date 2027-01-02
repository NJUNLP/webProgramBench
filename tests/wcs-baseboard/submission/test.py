#!/usr/bin/env python3
"""Exercise the real Hub client against a loopback dataset service."""
from contextlib import chdir, closing, contextmanager
import base64
import io
import json
import tarfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import sys
from threading import Thread
from urllib.parse import urlsplit
from uuid import uuid4
from unittest.mock import Mock, patch

from fixtures_submission import example
from wcs_cli.docker import docker_connection
from wcs_baseboard.snapshot import LABEL
from wcs_baseboard.evidence import digest, encode, read

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import cli, describe

SHA = "1" * 40


@contextmanager
def judge_image(work):
    repository = f"wcs/judge-bundle/demo/test-{work.name}"
    with closing(docker_connection().client()) as engine:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            tar.add(work / "workspace/demo/judge/workspace/evaluations/selected/package",
                    arcname="opt/wcs/judge-bundle/source/v1")
        label = json.dumps([{"package": "source/v1", "identity": "publication-id"}], separators=(",", ":"))
        engine.api.import_image_from_data(buf.getvalue(), repository, tag="latest",
                                          changes=[f"LABEL {LABEL}='{label}'"])
        try:
            assert engine.api.inspect_image(repository)["Config"]["Labels"][LABEL] == label
            yield
        finally:
            engine.api.remove_image(repository + ":latest")


def hub(dataset):
    files = {}
    expected = {"results.json", "README.md", "demo/group-1.tar.zst"}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.headers.get("Authorization") != "Bearer test-only-token":
                self.send_error(401)
                return
            route = urlsplit(self.path).path
            body = self.rfile.read(int(self.headers["Content-Length"]))
            url = f"http://127.0.0.1:{self.server.server_port}/datasets/example/demo"
            if route == "/api/repos/create":
                params = json.loads(body)
                assert params["name"] == "demo" and params["organization"] == "example"
                assert params["type"] == "dataset"
                assert params.get("visibility") == "private" or params.get("private") is True
                result = {"url": url}
            elif route == "/api/validate-yaml":
                result = {}
            elif route == "/api/datasets/example/demo/preupload/main":
                result = {"files": [{"path": f["path"], "uploadMode": "regular", "shouldIgnore": False}
                                    for f in json.loads(body)["files"]]}
            elif route == "/api/datasets/example/demo/commit/main":
                for line in body.splitlines():
                    row = json.loads(line)
                    if row["key"] == "header":
                        continue
                    assert row["key"] == "file"
                    name = row["value"]["path"]
                    assert name in expected
                    assert base64.b64decode(row["value"]["content"]) == (dataset / name).read_bytes()
                    files[name] = dataset / name
                assert set(files) == expected
                result = {"commitOid": SHA, "commitUrl": url + "/commit/" + SHA}
            else:
                self.send_error(404)
                return
            data = encode(result)
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            route = urlsplit(self.path).path
            prefix = f"/datasets/example/demo/resolve/{SHA}/"
            if route == "/api/whoami-v2":
                data = encode({"name": "example", "type": "user"})
                self.send_response(200)
            elif route in {"/api/datasets/example/demo", f"/api/datasets/example/demo/revision/{SHA}"}:
                from huggingface_hub.utils.sha import git_hash
                data = encode({"id": "example/demo", "sha": SHA,
                               "siblings": [{"rfilename": key, "size": path.stat().st_size,
                                             "blobId": git_hash(path.read_bytes())}
                                            for key, path in files.items()]})
                self.send_response(200)
            elif route.startswith(prefix) and route[len(prefix):] in files:
                path = files[route[len(prefix):]]
                data = path.read_bytes()
                self.send_response(200)
                self.send_header("ETag", digest(path))
                self.send_header("X-Repo-Commit", SHA)
            else:
                self.send_error(404)
                return
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        do_HEAD = do_GET

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def wizard_run(work):
    from huggingface_hub import constants
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from wcs_baseboard import cli as baseboard, evaluations, images, wizard

    assert constants.ENDPOINT == os.environ["HF_ENDPOINT"]
    image = read(work / "workspace/tasks/example/output/evaluations/eval-demo/result.json")["image"]
    _, bundles = evaluations.local_images()
    client = Mock()
    client.api.inspect_image.return_value = {"Id": image["image_id"]}
    client.api.push.return_value = [{"aux": {"Digest": "sha256:" + "b" * 64}}]
    result, events = work / "published.json", work / "published.events.jsonl"
    args = ["submission", "publish", "-o", "human", "-o", f"json={result}", "-o", f"event={events}"]
    print("wcs-baseboard", *args, flush=True)
    with (chdir(work), patch.object(images, "docker_connection") as docker,
          patch("wcs_baseboard.selection.auth.load_config") as config,
          patch.object(evaluations, "local_images", return_value=({image["value"]: image["image_id"]}, bundles)),
          patch.object(sys.stdin, "isatty", return_value=True), patch.object(sys.stderr, "isatty", return_value=True),
          patch.object(wizard, "create_output", return_value=DummyOutput()),
          create_pipe_input() as pipe, create_app_session(input=pipe)):
        config.return_value.resolve_authconfig.return_value = {"username": "docker-user"}
        docker.return_value.client.return_value = client
        # Accept model, sites, registry and namespace. Replace the name and confirm.
        pipe.send_text("\r\r\r\r\x01\x0bdemo\r\r\r")
        code = baseboard.main(args)
    client.api.push.assert_called_once_with("ghcr.io/docker-user/wcs/infer-result", tag="demo-candidate",
                                            stream=True, decode=True)
    doc = read(result)
    assert doc["status"] == "ok" and doc["data"]["revision"] == SHA
    assert json.loads(events.read_text().splitlines()[-1])["data"] == {"exit_code": code, "result": doc}
    pr = work / "submissions/example/demo"
    if (pr / "images.json").stat().st_mode & 0o040 and pr.parent.stat().st_mode & 0o050 == 0o050:
        assert pr.stat().st_mode & 0o050 == 0o050
    assert read(pr / "submission.json") == read(work / "pr/submission.json")
    assert read(pr / "images.json") == {image["value"]: "ghcr.io/docker-user/wcs/infer-result@sha256:" + "b" * 64}
    assert not list((work / "workspace/.submissions").glob("*/plan.json"))


if __name__ == "__main__":
    describe(SCENE, "Publish interactively with a simulated registry, pin HF evidence, verify all nodes and reject changed metadata. "
             "Only the local fixture receives data. Clean this scene with reset.py.")
    work = SCENE / "output" / uuid4().hex
    folder = example(work)
    def run(action, *args, expected=0):
        return cli(SCENE, "wcs_baseboard", ["submission", action, *args],
                   action + str(expected), expected, cwd=work)
    data = run("export", folder.name, "--out", "dataset")["data"]
    assert data["websites"]["demo"] == {"perfect": 1, "total": 2, "groups": 1}
    with judge_image(work), hub(work / "dataset") as server:
        os.environ.update(HF_ENDPOINT=f"http://127.0.0.1:{server.server_port}", HF_HOME=str(work / "hf"),
                          HF_HUB_DISABLE_IMPLICIT_TOKEN="1", HF_HUB_DISABLE_TELEMETRY="1", NO_PROXY="127.0.0.1")
        os.environ.pop("HF_TOKEN", None)
        os.environ.pop("HUGGING_FACE_HUB_TOKEN", None)
        os.environ["HF_TOKEN_PATH"] = str(work / "hf/token")
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            (work / "dataset/.env").write_text("test-only")
            args = ["dataset", "--dataset", "example/demo", "--images", "demo.json", "--out", "pr"]
            assert "hf auth login" in run("push", *args, expected=1)["errors"][0]["message"]
            (work / "hf").mkdir(exist_ok=True)
            (work / "hf/token").write_text("test-only-token")
            pushed = run("push", *args)["data"]
            assert pushed["revision"] == SHA and pushed["url"].endswith("/tree/" + SHA)
            run("prepare", "--dataset", "example/demo", "--images", "demo.json", "--out", "prepared")
            assert read(work / "pr/submission.json") == read(work / "prepared/submission.json")
            assert {p.name for p in (work / "pr").iterdir()} == {"submission.json", "images.json"}
            result = run("verify", "pr")["data"]
            assert result["revision"] == SHA and result["websites"] == data["websites"]
            restored = run("restore", "pr", "--out", "restored")["data"]
            assert restored["websites"] == data["websites"]
            for file in (work / "workspace/demo/judge").rglob("*"):
                target = work / "restored" / file.relative_to(work / "workspace")
                if (file.is_symlink() or file.is_relative_to(work / "workspace/demo/judge/workspace/.config")
                        or "__pycache__" in file.parts or file.suffix == ".lock"):
                    assert not target.exists()
                elif file.is_file():
                    assert digest(file) == digest(target)
            wizard_run(work)
            metadata = work / "pr/submission.json"
            document = read(metadata)
            document["evidence"]["sha256"] = "0" * 64
            metadata.write_bytes(encode(document))
            assert "SHA-256" in run("verify", "pr", expected=1)["errors"][0]["message"]
        finally:
            server.shutdown()
