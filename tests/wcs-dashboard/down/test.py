"""Real CLI lifecycle verification; no Docker or Prefect processes are started."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import socket
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from support import dashboard_command, request, start, finish_server

SCENE = Path(__file__).resolve().parent


def exercise(scene):
    scene = Path(scene)
    other = scene / 'output/other-workspace'
    print('[测试] 后台启动、同工作区排他、不同工作区独立、down 与异常退出后的重启。', flush=True)
    work, url = start(scene)
    other_work = None
    try:
        print('[场景] CLI 已返回，后台 HTTP 服务继续响应；重复 serve 不会创建新实例。', flush=True)
        result = dashboard_command(scene, work, ['serve', '--port', '0'], 'duplicate', expected=1)
        assert result['errors'][0]['code'] == 'dashboard_running'
        assert result['data']['url'] == url
        alias = scene/'output/work-alias'
        if not alias.is_symlink():
            alias.symlink_to(work, target_is_directory=True)
        result = dashboard_command(scene, alias, ['serve', '--port', '0'], 'alias', expected=1)
        assert result['errors'][0]['code'] == 'dashboard_running'
        assert request(url, 'context')['directory'] == str(work)

        other_work, other_url = start(other)
        assert other_url != url
        assert request(other_url, 'context')['directory'] == str(other_work)
        print('[场景] 停掉当前工作区，其余工作区仍可访问；重复 down 成功。', flush=True)
        finish_server(scene)
        assert request(other_url, 'context')['directory'] == str(other_work)
        result = dashboard_command(scene, work, ['down'], 'down-again')
        assert result['data']['stopped'] is False

        print('[场景] 监听失败要返回失败并释放工作区锁，不能误报启动成功。', flush=True)
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1', 0))
            occupied.listen()
            result = dashboard_command(scene, work,
                ['serve', '--port', str(occupied.getsockname()[1])], 'occupied-port', expected=1)
            assert result['errors'][0]['code'] == 'dashboard_start_failed'

        print('[场景] 两个 CLI 同时启动相同工作区，必须仅有一个成功。', flush=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = [pool.submit(dashboard_command, scene, work,
                ['serve', '--port', '0'], f'race-{i}', None) for i in range(2)]
            results = [future.result() for future in pending]
        assert sorted(result['status'] for result in results) == ['error', 'ok']
        record = next(result['data'] for result in results if result['status'] == 'ok')
        (work/'dashboard-process.json').write_text(json.dumps(record))
        assert request(record['url'], 'context')['directory'] == str(work)
        finish_server(scene)

        print('[场景] 残留 PID 指向无关进程时，没有活动锁就只清理残留记录。', flush=True)
        import os
        import psutil
        stale = work/'workspace/.dashboard/server.json'
        stale.write_text(json.dumps({'pid': os.getpid(), 'created': psutil.Process().create_time()}))
        result = dashboard_command(scene, work, ['down'], 'stale-record')
        assert result['data']['stopped'] is False
        assert not stale.exists()
        print('[场景] 强制结束测试服务后，内核自动释放锁，同工作区可重新启动。', flush=True)
        start(scene)
        record = json.loads((work/'dashboard-process.json').read_text())
        process = psutil.Process(record['pid'])
        assert process.create_time() == record['created']
        process.kill()
        process.wait()
        start(scene)
    finally:
        try:
            finish_server(scene)
        finally:
            if other_work is not None:
                finish_server(other)
    print('[通过] 本场景后台进程全部关闭；日志和结果保留至 reset.py。', flush=True)


if __name__ == '__main__':
    exercise(SCENE)
