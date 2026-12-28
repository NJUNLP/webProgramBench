#!/usr/bin/env python3
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from workspace_support import reset
from docker_support import reset_docker


if __name__ == "__main__":
    reset_docker(HERE)
    reset(HERE)
