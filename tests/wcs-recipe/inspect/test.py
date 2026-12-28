#!/usr/bin/env python3
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from workspace_support import cli, describe


def main():
    describe(HERE, "检查最小实验的项目、片段、已确定引用与待分配资源；展示人工结果并校验 JSON，不启动容器。")
    result = cli(HERE, "wcs_recipe.cli", ["inspect", str(HERE / "experiment.yaml")], "inspect")
    data = result["data"]
    assert len(data["projects"]) == 2
    assert data["automatic_resources"]
    assert any(not item["deferred"] for item in data["references"])
    assert all("file" not in project for project in data["projects"].values())
    print(f"Results: {HERE / 'output'}")


if __name__ == "__main__":
    main()
