import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from workspace_support import cli, describe

SCENE = Path(__file__).resolve().parent


def main():
    describe(SCENE, "验证调用目录 .env、缺失配置兼容和不回显原文的配置错误。")
    output = SCENE / "output"
    output.mkdir(exist_ok=True)
    shutil.copyfile(SCENE / "inputs/valid.env", output / ".env")
    cli(SCENE, "wcs_resource_manager", ["host", "status"], "configured", cwd=output)
    shutil.copyfile(SCENE / "inputs/invalid.env", output / ".env")
    result = cli(
        SCENE, "wcs_resource_manager", ["host", "status"], "invalid", 1, cwd=output
    )
    assert result["errors"][0]["code"] == "settings_invalid"
    assert "example-do-not-echo" not in str(result)
    child = output / "child"
    child.mkdir(exist_ok=True)
    cli(
        SCENE, "wcs_resource_manager", ["host", "status"], "no-parent-search", cwd=child
    )
    print("清理：uv run python tests/wcs-cli/settings/reset.py")


if __name__ == "__main__":
    main()
