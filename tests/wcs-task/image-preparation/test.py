"""Run the native Prefect scheduling path with isolated image operations."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from prefect.testing.utilities import prefect_test_harness
from wcs_exp.workflow_runtime import runtime

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[2]))
from workflows.tasks import prepare_images as entry


def main():
    print('[测试] 验证独立构建、拉取并行，Judge 等待 Ground，失败时保留其他任务结果。', flush=True)
    output = SCENE / 'output'
    output.mkdir(exist_ok=True)
    plan = {
        'websites': ['fixture'],
        'builds': {entry.GROUND: {'ground': 'fixture-ground:latest'},
                   entry.JUDGE: {'judge': 'fixture-judge:latest'}},
        'pulls': [{'image': 'fixture-pull:latest', 'platform': None}],
    }
    pull_started = Event()
    ground_done = Event()
    trace = []

    def docker(arguments, **kwargs):
        if arguments[0] == 'pull':
            trace.append('pull started while Ground was pending')
            pull_started.set()
        elif arguments[-1] == 'ground':
            assert pull_started.wait(15), 'The pull never overlapped the build'
            trace.append('ground finished')
            ground_done.set()
        else:
            assert ground_done.is_set(), 'Judge started before Ground'
            trace.append('judge finished')
        failed = arguments[-1] == 'ground' and fail_ground
        return SimpleNamespace(returncode=int(failed), stdout='fixture Docker output\n', stderr='')

    def lookup(image):
        from docker.errors import ImageNotFound
        if image == 'fixture-pull:latest' and not pull_started.is_set():
            raise ImageNotFound(image)
        return SimpleNamespace(id='sha256:fixture')

    engine = SimpleNamespace(images=SimpleNamespace(get=lookup), close=lambda: None)
    connection = SimpleNamespace(run=docker, client=lambda: engine)
    with TemporaryDirectory(dir=output) as server, prefect_test_harness(server_startup_timeout=30):
        for fail_ground in (False, True):
            run_id = 'build-failure' if fail_ground else 'success'
            token = runtime.set(SimpleNamespace(root_flow_run_id=run_id))
            try:
                pull_started.clear()
                ground_done.clear()
                trace.clear()
                with patch.object(entry, 'image_plan', return_value=plan), \
                        patch.object(entry, 'current_settings', return_value=SimpleNamespace(cwd=Path(server))), \
                        patch.object(entry, 'docker_connection', return_value=connection):
                    state = entry.run(str(SCENE), return_state=True)
            finally:
                runtime.reset(token)
            assert state.is_failed() if fail_ground else state.is_completed(), state
            expected = ['pull started while Ground was pending', 'ground finished']
            if not fail_ground:
                expected.append('judge finished')
            assert trace == expected, trace
            report = SCENE / 'output/image-preparation' / run_id / 'result.json'
            assert report.is_file()
            print(f'[通过] {run_id}: {report}', flush=True)


if __name__ == '__main__':
    main()
