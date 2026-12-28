"""Build missing images; explicitly clean only a scene's test fixture images."""

from contextlib import closing
import json
import os
from pathlib import Path
import shlex
import subprocess

from docker.errors import DockerException, ImageNotFound
from wcs_resource_manager.connection import docker_connection

REPO = Path(__file__).resolve().parents[1]


def _compose_image(connection, compose, service):
    arguments = [
        "compose",
        "--env-file",
        os.devnull,
        "-f",
        str(Path(compose).resolve()),
    ]
    config = subprocess.run(
        ["docker", *arguments, "config", "--format", "json"],
        cwd=REPO,
        env=connection.environment,
        capture_output=True,
        text=True,
        check=True,
    )
    return arguments, json.loads(config.stdout)["services"][service]["image"]


def _stream(connection, arguments, path):
    command = ["docker", *arguments]
    print("[镜像准备] " + shlex.join(command), flush=True)
    with (
        path.open("w") as log,
        subprocess.Popen(
            command,
            cwd=REPO,
            env=connection.environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        ) as process,
    ):
        for line in process.stdout:
            print(line, end="", flush=True)
            log.write(line)
            log.flush()
        code = process.wait()
    if code:
        raise subprocess.CalledProcessError(code, command)


def ensure_images(scene, builds, *, pulls=()):
    scene = Path(scene).resolve()
    output = scene / "output"
    output.mkdir(parents=True, exist_ok=True)
    connection = docker_connection()
    with closing(connection.client()) as client:
        for compose, service in builds:
            arguments, tag = _compose_image(connection, compose, service)
            try:
                image = client.images.get(tag)
            except ImageNotFound:
                _stream(
                    connection,
                    [*arguments, "--progress", "plain", "build", service],
                    output / f"build-{service}.log",
                )
                image = client.images.get(tag)
                print(f"[镜像已构建] {tag}: {image.id}", flush=True)
            else:
                print(f"[镜像复用] {tag}: {image.id}", flush=True)
        for tag in pulls:
            try:
                client.images.get(tag)
            except ImageNotFound:
                name = tag.replace("/", "-").replace(":", "-")
                _stream(connection, ["image", "pull", tag], output / f"pull-{name}.log")
            else:
                print(f"[镜像复用] {tag}", flush=True)


def remove_test_images(builds):
    """Remove the fixture tags declared by these test-only Compose services."""
    if not builds:
        return
    connection = docker_connection()
    errors = []
    with closing(connection.client()) as client:
        # Derived images are built after their bases; remove them first.
        for compose, service in reversed(builds):
            _, tag = _compose_image(connection, compose, service)
            try:
                client.images.remove(tag, force=False, noprune=True)
                print(f"[测试镜像清理] {tag}", flush=True)
            except ImageNotFound:
                print(f"[测试镜像已清理] {tag}", flush=True)
            except DockerException as exc:
                errors.append(f"{tag}: {exc}")
    if errors:
        raise RuntimeError(
            "测试镜像未全部释放，可重试 reset.py -f：\n" + "\n".join(errors)
        )
