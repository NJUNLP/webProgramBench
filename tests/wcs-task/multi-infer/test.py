#!/usr/bin/env python3
"""Exercise the real dispatcher and live queue with controlled worker trials."""

import json
from pathlib import Path
import shutil
import sys
import time

from fastapi.testclient import TestClient

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
sys.path.insert(0, str(SCENE.parents[1]))
from task_support import start_worker
from workspace_support import cli, describe
from wcs_dashboard.app import create_app
from wcs_task import Task


WORK = SCENE / 'output/manual'


def wait_until(callback):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        value = callback()
        if value:
            return value
        time.sleep(.3)
    raise AssertionError(f'Timed out. See {WORK / "worker.log"}')


def main():
    describe(SCENE, '原生 Prefect 队列隔离并发推理 Task，验证排队、取消、删除、原地重试与清场重跑。')
    WORK.mkdir(parents=True)
    (WORK / '.env').write_text(f'PREFECT_SERVER_DATABASE_CONNECTION_URL=sqlite+aiosqlite:///{WORK / "fixture.db"}\n')
    shutil.copytree(REPO / 'workflows', WORK / 'workflows', ignore=shutil.ignore_patterns('__pycache__'))
    (WORK / 'AutoTestSuiteV2').symlink_to(REPO / 'AutoTestSuiteV2', target_is_directory=True)
    script = WORK / 'workflows/tasks/multi-infer.py'
    with script.open('a') as writer:
        writer.write('\n' + (SCENE / 'inputs/trial.py').read_text())
    experiment = WORK / 'experiments'
    experiment.mkdir()
    recipe = experiment / 'infer.yaml'
    recipe.write_text('projects: {fixture: [fixture.compose.yaml]}\nmetadata: {website: fixture, purpose: infer}\n')
    (experiment / 'models.yaml').write_text('providers: {fixture: {models: {alpha: {}}}}\n')
    start_worker(WORK)
    target = WORK / 'workspace/tasks/inference'
    created = cli(SCENE, 'wcs_task', ['init', str(target), '--kind', 'inference'], 'create', cwd=WORK)
    assert created['data']['kind'] == 'inference'
    assert Task.open(target).describe()['kind'] == 'inference'
    Task.initialize(WORK / 'workspace/tasks/general')
    params = {'directory': str(target)}
    with TestClient(create_app(WORK)) as dashboard:
        assert dashboard.get('/api/tasks/inference/options', params=params).json()['models'][0]['value'] == 'alpha'
        assert dashboard.get('/api/tasks/inference/options', params=params).json()['max_retries'] == 10
        assert dashboard.get('/api/tasks/inference/options', params={'directory': 'workspace/tasks/general'}).status_code == 400

        def set_limit(capacity):
            update = dashboard.put('/api/tasks/inference/capacity', json={**params, 'limit': capacity})
            assert update.json()['limit'] == capacity, update.text
            assert dashboard.get('/api/tasks/inference', params=params).json()['limit'] == capacity
            print('并发上限已更新', capacity, flush=True)

        def rows():
            result = dashboard.get('/api/tasks/inference', params=params)
            assert result.status_code == 200, result.text
            return result.json()['runs']

        def state(wanted, count):
            matching = [row for row in rows() if row['state'] == wanted and row.get('attempt')]
            return matching if len(matching) == count else None

        def stop_or_retry(row, action):
            result = dashboard.post('/api/tasks/inference/actions', json={
                **params, 'action': action,
                'targets': [{'attempt': row['attempt'], 'trial': row['trial'], 'batch': row['batch']['id']}],
            })
            assert result.status_code == 200 and not result.json()['items'][0].get('error'), result.text
            return result.json()['items'][0]

        def unblock(row, outcome='pass'):
            marker = target / 'output/inferences' / row['batch']['id'] / 'held' / row['attempt']
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(outcome)

        set_limit(1)
        for idx in range(2):
            source = WORK / f'batch-{idx}.json'
            source.write_text(json.dumps({
                'recipe': 'experiments/infer.yaml', 'name': f'Batch {idx}',
                'combinations': [{'model': 'alpha', 'repetitions': 2 if idx == 0 else 1}],
                **({'max_retries': 3} if idx == 1 else {}),
            }))
            cli(SCENE, 'wcs_task', ['workflow', 'run', 'workflows/tasks/multi-infer.py:run', str(target),
                                  '--params', str(source), '-d'], f'batch-{idx}', cwd=WORK)
        wait_until(lambda: state('queued', 2))
        initial = wait_until(lambda: state('running', 1))[0]
        set_limit(2)
        overlap = wait_until(lambda: state('running', 2))
        assert initial['attempt'] in {row['attempt'] for row in overlap}
        set_limit(1)
        assert len(state('running', 2)) == 2
        waiting = wait_until(lambda: state('queued', 1))[0]
        unblock(initial, 'fail')
        failed = wait_until(lambda: state('failed', 1))[0]
        assert wait_until(lambda: state('queued', 1))[0]['attempt'] == waiting['attempt']
        cancelled = stop_or_retry(waiting, 'cancel')
        assert cancelled['state'] == 'Cancelled'
        remaining = wait_until(lambda: state('running', 1))[0]
        assert stop_or_retry(remaining, 'delete')['skipped']
        cancelled_row = next(row for row in rows() if row['id'] == waiting['id'])
        assert cancelled_row['deletable']
        assert stop_or_retry(cancelled_row, 'delete')['deleted']
        assert all(row['id'] != waiting['id'] for row in rows())
        assert dashboard.get(f"/api/tasks/inference/{waiting['attempt']}/logs", params=params).status_code == 404
        assert wait_until(lambda: state('running', 1))[0]['attempt'] == remaining['attempt']
        unblock(remaining)
        retried = stop_or_retry(failed, 'retry')
        attempt = wait_until(lambda: state('running', 1))[0]
        assert attempt['attempt'] == retried['run_id'] and attempt['id'] == failed['id']
        assert attempt['attempts'] == [{'id': failed['attempt'], 'state': 'failed'}]
        unblock(attempt)
        completed = wait_until(lambda: state('completed', 2))
        assert {row['batch']['max_retries'] for row in rows()} == {3, 10}
        assert all(row['restartable'] and not row['retryable'] for row in completed)
        same = next(row for row in completed if row['id'] == failed['id'])
        restarted = stop_or_retry(same, 'restart')
        replacement = wait_until(lambda: state('running', 1))[0]
        assert replacement['id'] == same['id'] and replacement['attempt'] == restarted['run_id']
        evidence = target / 'output/inferences' / same['batch']['id'] / 'held' / f"{replacement['attempt']}.json"
        wait_until(evidence.is_file)
        assert json.loads(evidence.read_text()) == {'operation': 'restart', 'prior': same['attempt']}
        unblock(replacement)
        wait_until(lambda: state('completed', 2))
    print('通过。仅使用隔离的 Prefect worker 和测试队列。清理入口', SCENE / 'reset.py', flush=True)


if __name__ == '__main__':
    main()
