#!/usr/bin/env python3
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from workspace_support import cli, describe
from docker_support import live_project


def main():
    describe(HERE, "用常驻 BusyBox 作运行基线，检查另一个 Compose 的多类资源冲突、安全共享及固定 IP 冲突。脚本结束保留基线，由 reset.py 释放。")
    with live_project(HERE, HERE / "output" / "live", retain=True) as (project, render, subnet, port):
        for fixture, suffix, expected in [("planned-overlap.compose.yaml", "overlap", 3), ("planned-safe.compose.yaml", "safe", 0), ("planned-ip-overlap.compose.yaml", "ip", 3)]:
            candidate = render(fixture, f"{project}-{suffix}")
            print(f"\n[候选] {fixture}：预期{'无冲突' if expected == 0 else '有冲突'}，退出码 {expected}。", flush=True)
            checked = cli(HERE, "wcs_resource_manager", ["compose", "conflicts", str(candidate)], suffix, expected)
            codes = {item["code"] for item in checked["data"]["conflicts"]}
            if suffix == "overlap":
                assert {"subnet_overlap", "host_port_in_use", "volume_name_in_use", "bind_path_overlap"} <= codes
            elif suffix == "safe":
                assert codes == set()
            else:
                assert codes == {"ip_address_in_use"}
    print(f"Results: {HERE / 'output'}")


if __name__ == "__main__":
    main()
