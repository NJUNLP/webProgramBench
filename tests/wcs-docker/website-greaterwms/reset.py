"""Release only the GreaterWMS scene's two instances and local Prefect.

The command is idempotent: it destroys the second instance if a failed run left
it behind, destroys the main experiment, stops the scene-owned Prefect worker
and server, verifies every Docker container/network/volume and ledger borrowing
owned by the scene is gone, and removes scene-generated files from ``output/``
while preserving supervisor-owned files and build logs.
"""

import argparse
import sys
from pathlib import Path

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE))
sys.path.insert(0, str(SCENE.parents[1]))  # tests/
sys.path.insert(0, str(SCENE.parents[2]))  # repository root

from support import GreaterWmsScene  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("-f", action="store_true")
arguments = parser.parse_args()
GreaterWmsScene(SCENE).reset(force=arguments.f)
