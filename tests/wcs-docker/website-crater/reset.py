"""Release only the two Crater test experiments and their generated output."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from support import CraterScene

parser = argparse.ArgumentParser()
parser.add_argument("-f", action="store_true")
args = parser.parse_args()
CraterScene(Path(__file__).parent).reset(force=args.f)
