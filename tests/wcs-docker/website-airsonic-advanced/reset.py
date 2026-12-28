"""Release only this scene's two rendered experiments and their resources."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from website_scene import WebsiteScene  # noqa: E402


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("-f", action="store_true")
    arguments = parser.parse_args()
    WebsiteScene(Path(__file__).resolve().parent).reset(force=arguments.f)
