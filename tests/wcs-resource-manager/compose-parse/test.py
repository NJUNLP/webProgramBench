#!/usr/bin/env python3
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from workspace_support import cli, describe


def main():
    describe(HERE, "解析 BusyBox Compose 的资源及借用关系，检查名称、路径和动态资源警告；此场景不启动容器。")
    result = cli(HERE, "wcs_resource_manager", ["compose", "parse", str(HERE / "compose.yaml")], "parse")
    kinds = {resource["kind"] for resource in result["data"]["resources"]}
    assert {"project", "container", "network", "subnet", "ip_address", "host_port", "volume", "bind_path"} <= kinds
    assert result["data"]["borrowings"]
    print(f"Results: {HERE / 'output'}")


if __name__ == "__main__":
    main()
