#!/usr/bin/env python3
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from workspace_support import cli, describe


def main():
    describe(HERE, "组装 Agent 推理实验的三个项目，检查已知变量和 ref、保留 auto；一次导出，同时验证人工与 JSON 输出，不启动实验。")
    destination = HERE / "output" / "composes"
    if destination.exists():
        raise RuntimeError("Export already exists. Run this scenario's reset.py before retesting.")
    result = cli(HERE, "wcs_recipe.cli", ["assemble", str(HERE / "agent-inference.yaml"), "-dest", str(destination)], "assemble")
    assert Path(result["data"]["experiment_snapshot"]).read_bytes() == (HERE / "agent-inference.yaml").read_bytes()
    assert set(result["data"]["projects"]) == {"infrastructure", "website", "mailu"}
    assert all(Path(project["file"]).is_file() for project in result["data"]["projects"].values())
    assert all("name" not in project["compose"] for project in result["data"]["projects"].values())
    print(f"Results: {HERE / 'output'}")


if __name__ == "__main__":
    main()
