from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from support import ImmichScene

if __name__ == '__main__':
    ImmichScene(Path(__file__).parent).reset()
