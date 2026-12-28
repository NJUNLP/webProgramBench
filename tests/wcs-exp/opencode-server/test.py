"""Private OpenCode server startup: serialized boots, live yield and one retry."""
from contextlib import contextmanager
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch

SCENE = Path(__file__).resolve().parent
OUT = SCENE / 'output'
OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(SCENE.parents[2]))

from AutoTestSuite.shared import lib_opencode_server as server_module


def main():
    print('[测试] 私有 OpenCode Server：串行启动、调用期间存活、超时一次重试；不使用模型。', flush=True)
    calls = []

    @contextmanager
    def flaky_start(cwd, log_dir, environment, processes):
        calls.append('enter:' + cwd)
        if len(calls) == 1:
            raise TimeoutError('simulated hung server')
        try:
            assert 'exit:' + cwd not in calls  # The server must survive until the caller finishes.
            yield 'http://127.0.0.1:9'
            calls.append('used:' + cwd)
        finally:
            calls.append('exit:' + cwd)

    with patch.object(server_module, '_start_server', flaky_start):
        with server_module.private_server('a', 'logs', {}, None) as address:
            assert address == 'http://127.0.0.1:9'
            assert 'exit:a' not in calls
    assert calls == ['enter:a', 'enter:a', 'used:a', 'exit:a'], calls

    calls = []

    @contextmanager
    def hung_start(cwd, log_dir, environment, processes):
        calls.append(cwd)
        raise TimeoutError('simulated hung server')
        yield

    with patch.object(server_module, '_start_server', hung_start):
        try:
            with server_module.private_server('b', 'logs', {}, None):
                raise AssertionError('must not become ready')
        except TimeoutError:
            pass
    assert calls == ['b', 'b'], calls

    order, release = [], threading.Event()

    @contextmanager
    def slow_start(cwd, log_dir, environment, processes):
        order.append('enter:' + cwd)
        release.wait(5)
        order.append('ready:' + cwd)
        try:
            yield cwd
        finally:
            order.append('exit:' + cwd)

    results = {}

    def boot(name):
        with server_module.private_server(name, 'logs', {}, None) as address:
            results[name] = address

    with patch.object(server_module, '_start_server', slow_start):
        first = threading.Thread(target=boot, args=('first',))
        second = threading.Thread(target=boot, args=('second',))
        first.start()
        time.sleep(0.1)
        second.start()
        time.sleep(0.2)
        assert order == ['enter:first'], order
        release.set()
        first.join(5)
        second.join(5)
    assert order == ['enter:first', 'ready:first', 'exit:first',
                     'enter:second', 'ready:second', 'exit:second'], order
    assert results == {'first': 'first', 'second': 'second'}
    print('[通过] Server 在 with 块内保持存活、退出后清理；超时重试一次；启动串行不重叠。', flush=True)


if __name__ == '__main__':
    main()
