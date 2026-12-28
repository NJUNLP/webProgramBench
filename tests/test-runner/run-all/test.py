#!/usr/bin/env python3
from pathlib import Path

from checks import CASES

HERE = Path(__file__).resolve().parent


def main():
    print("[测试] 总入口的发现顺序、单次执行与失败复位；以下预期失败仅为模拟脚本，不启动 Docker。", flush=True)
    for name, description, check in CASES:
        print(f"\n[验证] {description}", flush=True)
        check(HERE / "output" / name)
        print(f"[断言通过] {name}", flush=True)


if __name__ == "__main__":
    main()
