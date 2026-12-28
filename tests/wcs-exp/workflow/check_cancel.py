"""Real worker + BusyBox regression: generic exec cancellation, with no business hooks."""

import json
from pathlib import Path
import sys
import time
from uuid import UUID

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import cli
from support import setup, wait_file, wait_terminal
from wcs_exp.prefect_config import client
from prefect.states import Cancelling
from managed_docker_support import remember
from wcs_resource_manager.compose import canonical_compose


def exercise(work, directory, settings, shared):
    peer = work/'peer-experiment'
    remember(work, peer)
    cli(SCENE, 'wcs_resource_manager', ['compose','render',str(work/'assembled'),'-dest',str(peer)], 'cancel-peer-render', cwd=work)
    cli(SCENE, 'wcs_exp', ['up',str(peer)], 'cancel-peer-up', cwd=work)
    peer_shared = Path(canonical_compose(peer/'main.compose.yaml')['services']['left']['volumes'][0]['source'])
    source = work / 'inputs/cancel_flows.py'
    def command(argv, name):
        return cli(SCENE, 'wcs_exp', argv, 'cancel-focus-' + name, cwd=work)['data']
    def submit(name, mode='task', target=None):
        params = work / (name + '.json'); params.write_text(json.dumps({'marker': name, 'mode': mode, 'target': str(target) if target else None}))
        value = command(['workflow','run',str(source)+':root',str(directory),'--params',str(params),'-d'],name+'-submit')
        wait_file((peer_shared if target else shared) / (name + '.started'))
        return value['run_id']
    other = submit('other')
    first = submit('cli', mode='library')
    receipt = command(['workflow','cancel',first],'request')
    assert receipt['process_cleanup']['confirmed']
    assert all(item.get('remote_running') is False for item in receipt['remote_executions'])
    command(['workflow','cancel',first],'repeat')
    assert wait_terminal(UUID(first), settings).state.is_cancelled()
    # Bypass the WCS command to simulate cancellation in the native Prefect UI.
    native = submit('native', mode='cli', target=peer)
    with client(settings) as connection:
        connection.set_flow_run_state(UUID(native), Cancelling())
    assert wait_terminal(UUID(native), settings).state.is_cancelled()
    path = directory / 'logs/workflows' / native / 'cancellation.json'
    wait_file(path)
    while not json.loads(path.read_text())['confirmed']:
        time.sleep(.05)
    # A second invocation in the same container must remain fully alive.
    probe = 'p=$(cat /work/cli.child.pid); if [ -r /proc/$p/status ] && ! grep -q "^State:.*Z" /proc/$p/status; then echo "cancelled child still alive"; exit 1; fi; p=$(cat /work/other.child.pid); kill -0 "$p"; echo "Cancelled child is gone; other workflow child is alive"'
    command(['exec',str(directory),'main/left','--','sh','-c',probe],'verify-children')
    command(['exec',str(peer),'main/left','--','sh','-c', 'p=$(cat /work/native.child.pid); if [ -r /proc/$p/status ] && ! grep -q "^State:.*Z" /proc/$p/status; then exit 1; fi; echo "Child-CLI process in dependency experiment is gone"'], 'verify-peer')
    with client(settings) as connection:
        assert not connection.read_flow_run(UUID(other)).state.is_final()
    command(['workflow','cancel',other],'other-cleanup')
    status = command(['status',str(directory)],'resident')
    assert all(s['state']=='running' for p in status['projects'] for s in p['services'])
    print('[通过] CLI 取消、原生 Prefect 取消、重复取消、嵌套调用、孤立子进程与运行隔离均正确；容器保持常驻。运行环境由 reset.py 释放。', flush=True)


def main():
    print('[测试] 通用取消：没有业务 hook 的嵌套 workflow，真实 BusyBox 中的 exec 及脱离父进程的子进程均退出；同容器的另一场运行不受影响。', flush=True)
    work = SCENE / 'output/cancel-generic'
    directory, settings, shared = setup(work)
    exercise(work, directory, settings, shared)


if __name__ == '__main__':
    main()
