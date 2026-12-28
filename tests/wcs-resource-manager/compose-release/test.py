import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from managed_docker_support import setup, remember, start
from workspace_support import cli, describe

SCENE = Path(__file__).resolve().parent


def exercise(work):
    source = setup(SCENE, work)
    assembled = work / "assembled"
    cli(
        SCENE,
        "wcs_recipe.cli",
        ["assemble", str(source), "-dest", str(assembled)],
        "release-assemble",
        cwd=work,
    )
    destinations = [work / "unstarted", work / "resident"]
    for path in destinations:
        remember(work, path)
    first = cli(
        SCENE,
        "wcs_resource_manager",
        ["compose", "render", str(assembled), "-dest", str(destinations[0])],
        "release-render-first",
        cwd=work,
    )["data"]
    before = {Path(p["file"]): Path(p["file"]).read_bytes() for p in first["projects"]}
    result = cli(
        SCENE,
        "wcs_resource_manager",
        ["compose", "release", str(destinations[0])],
        "release-unstarted",
        cwd=work,
    )
    assert not result["data"]["already_released"]
    assert all(p.read_bytes() == content for p, content in before.items())
    repeat = cli(
        SCENE,
        "wcs_resource_manager",
        ["compose", "release", str(destinations[0])],
        "release-again",
        cwd=work,
    )
    assert repeat["data"]["already_released"]
    second = cli(
        SCENE,
        "wcs_resource_manager",
        ["compose", "render", str(assembled), "-dest", str(destinations[1])],
        "release-render-resident",
        cwd=work,
    )["data"]
    assert {r["key"] for r in first["resources"] if r["kind"] == "host_port"} == {
        r["key"] for r in second["resources"] if r["kind"] == "host_port"
    }
    start(SCENE, work, second, "release-live")
    blocked = cli(
        SCENE,
        "wcs_resource_manager",
        ["compose", "release", str(destinations[1])],
        "release-blocked",
        3,
        cwd=work,
    )
    assert blocked["data"]["code"] == "release_blocked" and blocked["data"]["blockers"]
    actual = cli(
        SCENE,
        "wcs_resource_manager",
        ["compose", "actual", second["projects"][0]["name"]],
        "release-still-running",
        cwd=work,
    )
    assert all(
        container["state"] == "running" for container in actual["data"]["containers"]
    )
    return second


def main():
    describe(
        SCENE,
        "释放未启动预留，检查文件保留和候选复用；常驻 BusyBox 存在时 release 必须拒绝且保持容器运行。",
    )
    exercise(SCENE / "output" / "manual")
    print(f"[清理入口] uv run python {SCENE.relative_to(SCENE.parents[2])}/reset.py")


if __name__ == "__main__":
    main()
