#!/usr/bin/env python3
from contextlib import closing
import json
from pathlib import Path
import sys

from docker.errors import ImageNotFound
from wcs_cli.docker import docker_connection

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import reset


if __name__ == "__main__":
    for record in (SCENE / "output").glob("*/cleanup.json"):
        with closing(docker_connection().client()) as engine:
            names = json.loads(record.read_text())
            # Pulling by digest can retain a reference after the last tag goes away.
            for manifest in (record.parent / 'submission.json', record.parent / 'images/infer/tool.json'):
                if manifest.exists():
                    names.extend(json.loads(manifest.read_text()).values())
            for name in names:
                assert f"wcs-baseboard-test/{record.parent.name}" in name
                try:
                    engine.api.remove_image(name if ":" in name else name + ":latest")
                except ImageNotFound:
                    pass
    reset(SCENE)
