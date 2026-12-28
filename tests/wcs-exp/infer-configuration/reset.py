"""Release only this scene's experiment and Prefect services."""

from support import SCENE, cleanup, reset
import importlib.util

if __name__ == '__main__':
    output = SCENE / 'output'
    if output.exists():
        for path in output.rglob('owned.json'):
            cleanup(path.parent)
    spec = importlib.util.spec_from_file_location('commit_scene_reset', SCENE.parent / 'container-commit/reset.py')
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    helper.reset_images(SCENE)
    reset(SCENE)
