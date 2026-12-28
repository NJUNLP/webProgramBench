from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from support import FreeScoutScene

import argparse

p = argparse.ArgumentParser()
p.add_argument("-f", action="store_true")
args = p.parse_args()
FreeScoutScene(Path(__file__).parent).reset(force=args.f)
