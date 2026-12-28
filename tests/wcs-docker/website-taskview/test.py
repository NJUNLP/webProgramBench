"""Build missing images and exercise a real TaskView experiment.

Covers: four product images (target/api/migration/serena), full source mount in
Ground and Serena, declared initial account and personal workspace, native
project/list/task/tag/kanban/sprint/time-tracking/analytics/billing/invoice
flows, Magic Link registration and login, password registration confirmation,
password recovery, password-change code, project invitation with a real Mailu
mailbox and native role assignment, excluded-entry browser checks, native
Express export with failure protection, a second isolated instance, stop/up
persistence and website-only down -v reset.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import (
    BUSINESS_CAPABILITIES,
    DATABASE,
    DEPENDENCY_IMAGES,
    EXPORT_SELECTOR,
    OUTPUT,
    SCENE,
    BUILD_SERVICES,
    scene,
)


def main():
    current = scene()
    print(
        "[测试] TaskView 源码构建、单入口 SPA+API、初始账号与个人工作区、业务 CRUD、"
        "Mailu 邮件闭环、被排除入口浏览器检查、Serena、原生导出、stop/up 保留与网站独立重建。",
        flush=True,
    )
    print(
        "[声明] 构建服务=" + ", ".join(BUILD_SERVICES)
        + "；依赖镜像=" + ", ".join(DEPENDENCY_IMAGES)
        + f"；数据库={DATABASE['image']}（库名/用户 {DATABASE['name']}/{DATABASE['user']}）"
        + f"；导出 selector={EXPORT_SELECTOR}",
        flush=True,
    )
    print("[声明] 业务能力=" + ", ".join(BUSINESS_CAPABILITIES), flush=True)
    print(
        "[范围] 每个 experiment 使用自己的 PostgreSQL 16 与 Mailu；不连接原部署，"
        "不修改 FreeScout/CKAN 或其他实验资源。",
        flush=True,
    )
    current.run(after_business=lambda active: active.check("browser"))

    status = current.exp(["status", str(current.experiment)], "final-status")
    groups = {project["group"]: project for project in status["projects"]}
    website = {
        service["service"]: service["state"]
        for service in groups["website"]["services"]
    }
    for name in ("target", "api", "database"):
        assert website.get(name) == "running", website
    if "migration" in website:
        # The one-shot migration must have completed successfully, not restarted.
        assert website["migration"] == "exited", website
    assert {
        service["service"]: service["state"]
        for service in groups["analysis"]["services"]
    }["serena"] == "running"

    evidence = current.work / "evidence"
    evidence.mkdir(exist_ok=True)
    current.exp(
        [
            "copy",
            "out",
            str(current.experiment),
            "ground/ground",
            "/workspace/results/.",
            str(evidence),
        ],
        "copy-evidence",
    )
    summary = {
        "passed": True,
        "build_services": BUILD_SERVICES,
        "dependency_images": DEPENDENCY_IMAGES,
        "export_selector": EXPORT_SELECTOR,
        "database": DATABASE,
        "business_capabilities": list(BUSINESS_CAPABILITIES),
        "website_services": website,
    }
    (OUTPUT / "verification.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(
        "\n[通过] TaskView 真实功能、邮件闭环、前端排除项与资源隔离已验证。"
        f"\n[容器内访问] http://website.test\n[输出] {OUTPUT}"
        f"\n[释放] uv run python {SCENE / 'reset.py'}",
        flush=True,
    )


if __name__ == "__main__":
    main()
