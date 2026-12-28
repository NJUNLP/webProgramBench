#!/usr/bin/env python3
from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from managed_docker_support import cleanup
from postgres_support import cleanup_postgres
from wcs_cli import load_settings
from wcs_exp import prefect_server
from workspace_support import reset


if __name__ == "__main__":
    work = SCENE / "output" / "manual"
    if (work / "managed-test.json").is_file():
        settings = load_settings(work)
        if (work / "prefect").is_dir():
            assert settings.path("PREFECT_HOME") == work / "prefect"
            prefect_server.stop(settings)
        cleanup(SCENE, work, release_reservations=False)
        cleanup_postgres(work)
    reset(SCENE)
