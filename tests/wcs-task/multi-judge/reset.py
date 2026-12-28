from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from managed_docker_support import remember
from task_support import reset_scene
from wcs_task import Task

if __name__ == '__main__':
    work = SCENE / 'output/manual'
    directory = work / 'workspace/tasks/evaluation'
    if (directory / 'task.yaml').is_file():
        for path in set(Task.open(directory).describe()['experiments'].values()):
            target = Path(path).resolve()
            assert target.is_relative_to(work.resolve())
            remember(work, target)
    reset_scene(SCENE)
