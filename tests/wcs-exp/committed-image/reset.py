from importlib.util import spec_from_file_location, module_from_spec
from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from managed_docker_support import reset_managed
from workspace_support import reset

if __name__ == '__main__':
    reset_managed(SCENE)
    spec = spec_from_file_location('commit_reset', SCENE.parent / 'container-commit/reset.py')
    helper = module_from_spec(spec)
    spec.loader.exec_module(helper)
    helper.reset_images(SCENE)
    reset(SCENE)
