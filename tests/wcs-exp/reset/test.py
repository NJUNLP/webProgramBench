"""Real Docker scoped resets, preserving the other projects and reservations."""
from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from exp_support import setup, command
from workspace_support import describe


def main():
    describe(SCENE, '重建 website/mail 的容器和卷；验证数据清空，infra 和另一项目不受影响，借贷仍 reserved。')
    work = SCENE / 'output/manual'
    directory, _ = setup(SCENE, work)
    target = str(directory)
    command(SCENE, work, ['up', target], 'up')

    def status(label):
        data = command(SCENE, work, ['status', target], label)['data']
        assert data['reservation_state'] == 'reserved'
        assert not data['drift']
        return {project['group']: project['services'][0]['container_id'] for project in data['projects']}

    before = status('before')
    for group in ['website', 'mail']:
        command(SCENE, work, ['exec', target, group + '/resident', '--', 'sh', '-c', 'echo old >/state/old'], 'write-' + group)
    for group in ['website', 'mail']:
        command(SCENE, work, ['reset', target, group], 'reset-' + group)
        after = status('after-' + group)
        assert after[group] != before[group]
        assert all(after[other] == before[other] for other in before if other != group)
        command(SCENE, work, ['exec', target, group + '/resident', '--', 'test', '!', '-e', '/state/old'], 'empty-' + group)
        before = after
    command(SCENE, work, ['reset', target, 'website'], 'repeat-reset')
    status('repeat-status')
    command(SCENE, work, ['reset', target, 'unknown'], 'unknown-project', 1)
    print('[通过] 局部重置清空卷、保留其他容器及借贷。清理入口：uv run python tests/wcs-exp/reset/reset.py', flush=True)


if __name__ == '__main__':
    main()
