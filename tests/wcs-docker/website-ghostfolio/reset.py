"""Release only this scene's two experiments, resources and artifacts."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from website_scene import WebsiteScene

parser = argparse.ArgumentParser()
parser.add_argument("-f", action="store_true")
args = parser.parse_args()
WebsiteScene(Path(__file__).parent).reset(force=args.f)
