from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import cli, reset

work = SCENE / 'output/work'
for name in ('rendered-b', 'rendered-a'):
    destination = work / name
    if (destination / 'experiment.yaml').exists():
        cli(SCENE, 'wcs_resource_manager', ['compose', 'release', str(destination)],
            'release-' + name, cwd=work)
reset(SCENE)
