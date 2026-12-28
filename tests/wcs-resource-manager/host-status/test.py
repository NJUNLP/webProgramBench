#!/usr/bin/env python3
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from workspace_support import cli, describe


def main():
    describe(HERE, "检查宿主 CPU、内存、文件系统与 Docker 总览；展示人工结果并校验 JSON 快照。")
    result = cli(HERE, "wcs_resource_manager", ["host", "status", "--path", str(HERE)], "status")
    host = result["data"]["host"]
    assert abs(host["cpu"]["busy_percent"] + host["cpu"]["idle_percent"] - 100) < 0.1
    assert 0 <= host["memory"]["available_bytes"] <= host["memory"]["total_bytes"]
    assert host["filesystems"]
    print(f"Results: {HERE / 'output'}")


if __name__ == "__main__":
    main()
