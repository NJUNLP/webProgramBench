"""Release only this scene's experiments and generated test artifacts."""

import argparse
import sys
from pathlib import Path

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE))
sys.path.insert(0, str(SCENE.parents[1]))

from scene import Scene  # noqa: E402


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-f",
        action="store_true",
        help="report that product images are retained (this scene has none test-only)",
    )
    arguments = parser.parse_args()
    Scene().reset(force=arguments.f)
