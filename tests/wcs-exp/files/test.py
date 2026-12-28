"""Real BusyBox files and runtime tmpfs; no language runtime added to the image."""
import base64
import json
from pathlib import Path
import signal
import subprocess
import sys
import time

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from exp_support import setup, command
from workspace_support import describe
from wcs_exp.files import content_bytes


def main():
    describe(SCENE, '容器文件：BusyBox 无 Python；普通/二进制/Unicode/符号链接、字节分段、tmpfs、运行/停止、实时追加/轮转/截断和 Ctrl-C 只结束观察。每条命令同时取得 human/json/event。')
    work = SCENE / 'output/manual'
    directory, _ = setup(SCENE, work)
    def cli(argv, label, expected=0):
        return command(SCENE, work, argv, label, expected)['data']
    def exec_(script, label):
        return cli(['exec', str(directory), 'tools/worker', '--', 'sh', '-c', script], label)
    cli(['up', str(directory)], 'up')
    assets = work / 'assets'; assets.mkdir()
    (assets / '中文 文档.txt').write_text('第一行\nhello world\n')
    (assets / 'binary.bin').write_bytes(bytes(range(256)))
    (assets / 'quote;touch INJECTED').write_text('literal filename')
    (assets / 'newline\nname.txt').write_text('newline filename')
    exec_('mkdir -p /workspace/files; printf "first\\n" > /scratch/live.log', 'prepare')
    cli(['copy', 'in', str(directory), 'tools/worker', str(assets) + '/.', '/workspace/files'], 'copy-fixtures')
    exec_('ln -s "中文 文档.txt" /workspace/files/link.txt; ln -s /workspace/files /workspace/link', 'links')
    prefix = ['files', 'list', str(directory), 'tools/worker']
    listing = cli(prefix + ['/workspace/files'], 'list')
    assert {e['name'] for e in listing['entries']} == {p.name for p in assets.iterdir()} | {'link.txt'}
    links = cli(prefix + ['/workspace'], 'directory-links')
    assert next(e for e in links['entries'] if e['name'] == 'link')['directory']
    cli(prefix + ['/workspace/link'], 'list-directory-link')
    read = ['files', 'read', str(directory), 'tools/worker']
    value = cli(read + ['/workspace/files/中文 文档.txt'], 'text')
    assert value['content'] == (assets / '中文 文档.txt').read_text() and value['encoding'] == 'utf-8'
    assert content_bytes(cli(read + ['/workspace/files/中文 文档.txt', '--offset', '1', '--size', '2'], 'partial-utf8')) == (assets / '中文 文档.txt').read_bytes()[1:3]
    assert content_bytes(cli(read + ['/workspace/files/binary.bin'], 'binary')) == bytes(range(256))
    assert cli(read + ['/workspace/files/link.txt'], 'file-link')['content'] == value['content']
    assert cli(read + ['/workspace/files/quote;touch INJECTED'], 'literal-path')['content'] == 'literal filename'
    cli(read + ['/does-not-exist'], 'missing', 1)
    events, final, human = [SCENE / 'output' / name for name in ('follow.events.jsonl', 'follow.json', 'follow.human.log')]
    with human.open('w') as log:
        process = subprocess.Popen([sys.executable, '-m', 'wcs_exp', *read, '/scratch/live.log', '--follow',
            '-o', 'human', '-o', 'json=' + str(final), '-o', 'event=' + str(events)], cwd=work, stdout=log, stderr=log)
        def chunks():
            return [json.loads(line)['data'] for line in events.read_text().splitlines() if line and json.loads(line)['type'] == 'wcs.command.progress'] if events.exists() else []
        def wait(predicate):
            deadline = time.monotonic() + 20
            while not predicate(chunks()):
                assert process.poll() is None and time.monotonic() < deadline, human.read_text()
                time.sleep(0.05)
        try:
            wait(lambda rows: any(r.get('content') == 'first\n' for r in rows))
            assert process.poll() is None, 'First event must precede command completion'
            exec_('printf "追加\\n" >> /scratch/live.log', 'append')
            wait(lambda rows: any(r.get('content') == '追加\n' for r in rows))
            exec_('mv /scratch/live.log /scratch/old.log; printf "replacement\\n" > /scratch/live.log', 'rotate')
            wait(lambda rows: any(r.get('reset') and r.get('content') == 'replacement\n' for r in rows))
            exec_(': > /scratch/live.log', 'truncate')
            wait(lambda rows: sum(bool(r.get('reset')) for r in rows) >= 2)
            process.send_signal(signal.SIGINT)
            assert process.wait(timeout=20) == 0
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT); process.wait()
    print(human.read_text(), end='', flush=True)
    result = json.loads(final.read_text())
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    assert rows[-1]['data']['result'] == result and result['data']['interrupted']
    cli(['status', str(directory)], 'after-observation')
    cli(['stop', str(directory)], 'stop')
    assert cli(read + ['/workspace/files/中文 文档.txt'], 'stopped-text')['content'] == value['content']
    assert cli(prefix + ['/workspace/files'], 'stopped-list')['entries']
    assert cli(prefix + ['/workspace/link'], 'stopped-directory-link')['entries']
    cli(['up', str(directory)], 'resume')
    print('[通过] 目录、字节读取及 stopped archive 正确；tmpfs 增量实时可见，轮转/截断重置，结束订阅未结束业务容器。运行资源保留至 reset.py。', flush=True)


if __name__ == '__main__':
    main()
