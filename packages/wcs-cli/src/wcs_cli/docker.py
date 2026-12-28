"""Resolve Docker's endpoint once and share it with SDK and CLI calls."""

import json
import os
import subprocess
from dataclasses import dataclass

import docker


@dataclass(frozen=True)
class DockerConnection:
    endpoint: str

    def client(self):
        return docker.DockerClient(
            timeout=None, **docker.utils.kwargs_from_env(self.environment)
        )

    @property
    def environment(self):
        values = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("COMPOSE_")
            and k not in ("DOCKER_CONTEXT", "DOCKER_HOST")
        }
        values.update(DOCKER_HOST=self.endpoint, COMPOSE_DISABLE_ENV_FILE="1")
        return values

    def run(self, arguments, **kwargs):
        return subprocess.run(
            ["docker", *arguments],
            env=self.environment,
            capture_output=True,
            check=False,
            **kwargs,
        )


def docker_connection():
    if os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"):
        return DockerConnection(os.environ["DOCKER_HOST"])
    result = subprocess.run(
        ["docker", "context", "inspect", "--format", "{{json .Endpoints.docker.Host}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError("cannot inspect the active Docker context")
    endpoint = json.loads(result.stdout)
    if not isinstance(endpoint, str) or not endpoint:
        raise ValueError("Docker context has no endpoint")
    return DockerConnection(endpoint)
