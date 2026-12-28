"""Build missing images and exercise a real Kolibri experiment."""

import sys
from pathlib import Path

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE))
sys.path.insert(0, str(SCENE.parents[1]))

from support import KolibriScene  # noqa: E402


def after_business(scene):
    """Real Chromium checks for the removed front-end entries, then evidence."""
    scene.check("ui")
    (scene.work / "evidence").mkdir(parents=True, exist_ok=True)
    scene.exp(
        [
            "copy",
            "out",
            str(scene.experiment),
            "ground/ground",
            "/workspace/results/.",
            str(scene.work / "evidence"),
        ],
        "copy-evidence",
    )


def main():
    scene = KolibriScene(SCENE)
    print(
        "[测试] Kolibri 源码构建、初始设施/管理员、班级与角色、自助注册、"
        "浏览器排除项、Serena、默认导出 workflow/失败保护、stop/up 保留、"
        "down -v 重置与双实例隔离。邮件不适用（无原生邮件子系统）。",
        flush=True,
    )
    print(
        f"[声明] 构建服务={list(scene.build_services())}；"
        f"依赖镜像={scene.dependency_images()}；"
        f"导出 selector={scene.EXPORT_SELECTOR}（由默认 workflow 按标签发现）；"
        "数据库=PostgreSQL 16 website/website；"
        "资源池=10.236.0.0/16，宿主端口 58000-58999，/28 子网；"
        f"业务能力={scene.CAPABILITIES}。",
        flush=True,
    )
    print(
        f"[清理入口] 本场景环境保留至显式释放：uv run python {SCENE / 'reset.py'}",
        flush=True,
    )
    scene.run(after_business=after_business)


if __name__ == "__main__":
    main()
