from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import SCENE, WORK, EXPERIMENT, execute, exp, setup
from reset import reset


def run_checks():
    exp(['copy', 'in', str(EXPERIMENT), 'ground/ground', str(SCENE / 'inputs/workspace') + '/.', '/workspace'], 'copy-code')
    execute(['python3', '/workspace/check.py', 'environment'], 'environment')
    execute(['python3', '/workspace/check.py', 'serena'], 'serena')
    execute(['python3', '/workspace/check.py', 'opencode'], 'opencode-mcp')
    execute(['python3', '/workspace/check.py', 'browser'], 'browser')
    execute(['python3', '/workspace/check.py', 'peers'], 'peers')
    failed = execute(['sh', '-c', 'echo intentional-failure >&2; exit 7'], 'failed-task', 1)
    assert failed['process_exit_code'] == 7
    before = exp(['status', str(EXPERIMENT)], 'before-restart')
    assert all(s['state'] == 'running' for p in before['projects'] for s in p['services'])
    exp(['stop', str(EXPERIMENT)], 'stop')
    exp(['up', str(EXPERIMENT)], 'resume')
    execute(['python3', '-c', 'from pathlib import Path; assert Path("/workspace/results/browser.png").exists(); print("persistent artifacts OK")'], 'persistent')
    results = WORK / 'export'
    results.mkdir()
    exp(['copy', 'out', str(EXPERIMENT), 'ground/ground', '/workspace/results/.', str(results)], 'export')
    assert (results / 'browser.png').read_bytes().startswith(b'\x89PNG')
    print(f'[产物] {results}', flush=True)


def main():
    print('[测试] Ubuntu ground：环境、常驻 exec、真实 Chrome/DevTools、网站侧 Serena、HTTP/SQL 与持久产物。', flush=True)
    print('[范围] 邮件/模型端点是协议测试替身；不执行付费 LLM 或完整 Testsuite 生成。', flush=True)
    setup()
    try:
        run_checks()
    finally:
        reset(keep_output=True)


if __name__ == '__main__':
    main()
