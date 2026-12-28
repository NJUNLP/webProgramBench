"""Release only the CKAN scene's two instances, volumes and reservations."""

import argparse
from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[2]))
sys.path.insert(0, str(SCENE))
from scene import CkanScene  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("-f", action="store_true")
arguments = parser.parse_args()
CkanScene(SCENE).reset(force=arguments.f)
