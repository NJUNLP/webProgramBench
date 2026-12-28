"""Release only the resident services and artifacts created by this scene."""
from pathlib import Path
import shutil
import sys

SCENE=Path(__file__).resolve().parent
sys.path.insert(0,str(SCENE.parents[2]/'tests'))
from workspace_support import cli

work=SCENE/'output/work'
if (work/'rendered/experiment.yaml').exists():
    cli(SCENE,'wcs_exp',['destroy',str(work/'rendered')],'reset-destroy',cwd=work)
if (SCENE/'output').exists():shutil.rmtree(SCENE/'output')
print('[复位] 仅释放 website-export 场景的容器、卷、网络、借贷与产物。')
