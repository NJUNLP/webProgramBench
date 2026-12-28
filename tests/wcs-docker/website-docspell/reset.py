from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from support import DocspellScene

import argparse

parser = argparse.ArgumentParser()
parser.add_argument("-f", action="store_true")
arguments = parser.parse_args()
DocspellScene(Path(__file__).parent).reset(force=arguments.f)
