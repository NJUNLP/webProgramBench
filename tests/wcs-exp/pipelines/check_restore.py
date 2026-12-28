"""Native restore workflow plumbing without modifying a real experiment."""

from contextlib import asynccontextmanager
from unittest.mock import patch

from workflows.testsuite import maintenance


async def exercise_restore(output):
    print('[测试] 独立恢复 workflow：checkpoint 名称、文件选择器路径、容器路径共用同一 Task。', flush=True)
    directory = output / 'restore-experiment'
    host = directory / 'workspace/AutoTestSuite'
    remote = '/workspace/AutoTestSuite'
    calls = []

    @asynccontextmanager
    async def execution(*args):
        yield host, remote, {'restore': '/control/restore'}

    def command(directory, service, path, control, script, arguments):
        calls.append({'service': service, 'remote': path, 'control': control,
                      'script': script, 'arguments': arguments})
        return {'checkpoint': arguments[-1]}

    suffix = 'DataGathering/output/archived/refine1-data/snapshot.json'
    expected = [
        ('original', 'original'),
        ('workspace/AutoTestSuite/' + suffix, remote + '/' + suffix),
        (str(host / suffix), remote + '/' + suffix),
        (remote + '/' + suffix, remote + '/' + suffix),
    ]
    with (patch.object(maintenance, '_execution', execution),
          patch.object(maintenance, '_location', return_value=(host, remote)),
          patch.object(maintenance, 'command', side_effect=command)):
        for selected, target in expected:
            result = await maintenance.restore(str(directory), checkpoint=selected)
            assert result['checkpoint'] == target
            assert calls[-1]['arguments'] == ['restore', '--checkpoint', target]
            assert calls[-1]['service'] == 'ground/ground'
            assert calls[-1]['control'] == '/control/restore'
    assert maintenance.restore.wcs.top_level
    assert maintenance.restore.wcs.children == (maintenance.restore_task,)
    return {'checkpoint_paths': calls, 'independent_entrypoint': True}
