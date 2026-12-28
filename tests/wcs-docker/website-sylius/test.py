"""Real Sylius acceptance scene; images are built only when missing."""

import sys
from pathlib import Path

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE))
sys.path.insert(0, str(SCENE.parents[1]))

from scene import (  # noqa: E402
    CAPABILITIES,
    DATABASE,
    DEPENDENCY_IMAGES,
    EXPORT_SELECTOR,
    RESOURCE_POOL,
    HOST_PORT_RANGE,
    Scene,
)


def main():
    print(
        "[测试] Sylius v2.3.1 真实适配验收\n"
        "  运行层：单 target 容器（nginx + php-fpm）+ 原生 PostgreSQL 16 database；"
        "无 Redis/worker，Messenger 全部 sync。\n"
        f"  镜像：compose.build.yaml 的 target/serena；依赖镜像 {', '.join(DEPENDENCY_IMAGES)}。\n"
        f"  导出：{EXPORT_SELECTOR} 上的 io.webclonesuite.export-inputs=true，"
        "由默认 workflows/testsuite/export.py:run 不传 service 发现。\n"
        f"  数据库：{DATABASE['engine']} {DATABASE['version']}（{DATABASE['image']}），"
        "禁止 SQLite/MySQL/MariaDB。\n"
        f"  资源池：{RESOURCE_POOL}，宿主端口 {HOST_PORT_RANGE}，共享工作区借贷表，仅释放本场景实验。\n"
        "  业务能力：\n    - " + "\n    - ".join(CAPABILITIES) + "\n"
        "  预期：每条 WCS 命令只执行一次并同时核对 human/json/event；"
        "business 创建唯一 taxon 标记、上传真实头像、真实注册/新邮件验证/重置、"
        "JWT API 与 offline Payum 结账；persistent 保留，fresh 恢复 seed 并失效旧 token；"
        "第二实例同域名同账号隔离；导出整包原子发布，阶段失败与发布边界 SIGKILL 保留旧包；"
        "Serena 对 php/typescript 各做离线 probe 与运行时 MCP 查询。",
        flush=True,
    )
    print(
        "[断言] 任一业务、隔离、持久化、恢复、导出或 Serena 检查失败，本命令以非零退出码结束。",
        flush=True,
    )
    print(
        f"[清理] 本场景保留 Docker 环境供检查；释放入口：uv run python {SCENE / 'reset.py'}",
        flush=True,
    )
    Scene().run()


if __name__ == "__main__":
    main()
