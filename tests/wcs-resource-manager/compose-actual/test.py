#!/usr/bin/env python3
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from workspace_support import cli, describe
from docker_support import live_project


def main():
    describe(HERE, "启动常驻 BusyBox，验证 exec 成功或失败后环境仍运行；查询实际网络、IP、端口和挂载。脚本结束保留环境，由 reset.py 释放。")
    with live_project(HERE, HERE / "output" / "live", retain=True) as (project, render, subnet, port):
        actual = cli(HERE, "wcs_resource_manager", ["compose", "actual", project], "actual")
        assert actual["data"]["found"] is True
        assert len(actual["data"]["containers"]) == 1
        assert actual["data"]["containers"][0]["active"] is True
        assert len(actual["data"]["networks"]) == 2
        assert len(actual["data"]["volumes"]) == 1
    print(f"Results: {HERE / 'output'}")


if __name__ == "__main__":
    main()
