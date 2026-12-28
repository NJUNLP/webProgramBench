#!/usr/bin/env python3
"""Run scenario test.py entries once, sequentially, with scoped resets."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


HERE = Path(__file__).resolve().parent


def _invoke(script: Path) -> int:
    print(f"[执行] {script}", flush=True)
    try:
        return subprocess.run(
            [sys.executable, "-u", str(script)],
            cwd=script.parent,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        ).returncode
    except OSError as error:
        print(f"[启动失败] {script}: {error}", file=sys.stderr, flush=True)
        return 1


def run_all(root: Path = HERE) -> int:
    root = root.resolve()
    tests = sorted(root.glob("*/*/test.py"))
    if not tests:
        print(f"[错误] {root} 下没有 tests/<包名>/<场景>/test.py。", flush=True)
        return 2
    missing = [test.with_name("reset.py") for test in tests if not test.with_name("reset.py").is_file()]
    if missing:
        for reset in missing:
            print(f"[错误] 缺少复位入口：{reset}", file=sys.stderr, flush=True)
        return 2

    print(f"[总测试] 发现 {len(tests)} 个场景，按路径排序逐个执行。", flush=True)
    results = []
    interrupted = False
    for index, test in enumerate(tests, 1):
        name = str(test.parent.relative_to(root))
        reset = test.with_name("reset.py")
        print(f"\n===== [{index}/{len(tests)}] {name} =====", flush=True)
        print("[准备] 复位该场景的旧产物和运行资源。", flush=True)
        reset_code = _invoke(reset)
        if reset_code:
            results.append((name, None, reset_code))
            print("[停止] 准备复位失败，未执行本场景测试。", flush=True)
            break

        try:
            test_code = _invoke(test)
        except KeyboardInterrupt:
            test_code = 130
            interrupted = True
            print("\n[中断] 正在复位当前场景。", flush=True)
        finally:
            print("[清理] 测试结束，执行本场景 reset.py。", flush=True)
            try:
                reset_code = _invoke(reset)
            except KeyboardInterrupt:
                reset_code = 130
                interrupted = True
                print("\n[中断] 清理被打断，请手动运行该场景 reset.py。", flush=True)
        results.append((name, test_code, reset_code))
        if interrupted or reset_code:
            print("[停止] 已中断或清理失败，后续场景不执行。", flush=True)
            break

    print("\n===== 总测试结果 =====", flush=True)
    passed = 0
    for name, test_code, reset_code in results:
        ok = test_code == reset_code == 0
        passed += ok
        test_status = "未执行" if test_code is None else str(test_code)
        print(f"[{'通过' if ok else '失败'}] {name}：test={test_status}，reset={reset_code}", flush=True)
    skipped = len(tests) - len(results)
    print(f"通过 {passed}，失败 {len(results) - passed}，未执行 {skipped}，总计 {len(tests)}。", flush=True)
    return 130 if interrupted else (0 if passed == len(tests) else 1)


if __name__ == "__main__":
    try:
        raise SystemExit(run_all())
    except KeyboardInterrupt:
        print("\n[中断] 总测试停止。", file=sys.stderr)
        raise SystemExit(130)
