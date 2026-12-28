from pathlib import Path
import sys
SCENE=Path(__file__).resolve().parent
sys.path.insert(0,str(SCENE.parent))
from support import reset
if __name__=='__main__':reset(SCENE)
