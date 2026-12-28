"""Build missing images and exercise a real GreaterWMS experiment.

Run from the repository root:

    uv run python tests/wcs-docker/website-greaterwms/test.py

Scene declarations (build services, pulled dependencies, export selector,
database, resource pool, Prefect lifecycle) live in ``support.py``.  This entry
point adds the site-specific steps that cannot run in the shared helpers:

* the native XLSX template import, which needs pandas/openpyxl and therefore
  runs inside the website container;
* a real Chromium flow through the prebuilt SPA (registration dialog,
  pagination, API docs, warehouse edit/readback, absent publish/recall controls
  and zero marketplace requests), which the shared dump-dom helper cannot provide;
* native ASGI WebSocket message delivery between two connected clients.
"""

import json
import re
import sys
from pathlib import Path

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
sys.path.insert(0, str(SCENE))
sys.path.insert(0, str(REPO / "tests"))

from support import (  # noqa: E402
    ACCOUNT,
    BUILD_SERVICES,
    EXPORT_SELECTOR,
    HOST_PORTS,
    PASSWORD,
    PULL_IMAGES,
    RESOURCE_POOL,
    SITE_DIR,
    GreaterWmsScene,
)


MAIL_PATTERN = re.compile(
    r"send_mail|EMAIL_HOST|EMAIL_BACKEND|EMAIL_PORT|smtplib|django\.core\.mail",
    re.IGNORECASE,
)
EMAIL_FIELD = re.compile(r"EmailField", re.IGNORECASE)
SKIP_PARTS = {".git", "node_modules", "__pycache__", "media", "logs"}


def mail_not_applicable(scene):
    """Record source evidence for the mail closure instead of faking SMTP."""
    hits = []
    email_fields = []
    source = SITE_DIR / "src"
    for path in source.rglob("*.py"):
        if SKIP_PARTS & set(path.parts):
            continue
        text = path.read_text(errors="replace")
        for match in MAIL_PATTERN.finditer(text):
            hits.append(
                {
                    "file": path.relative_to(source).as_posix(),
                    "match": match.group(0),
                }
            )
        for match in EMAIL_FIELD.finditer(text):
            email_fields.append(
                {
                    "file": path.relative_to(source).as_posix(),
                    "match": match.group(0),
                }
            )
    assert not hits, hits
    assert not email_fields, email_fields
    evidence = scene.output / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "mail-not-applicable.json").write_text(
        json.dumps(
            {
                "applicable": False,
                "python_files_scanned": sum(
                    1
                    for path in source.rglob("*.py")
                    if not SKIP_PARTS & set(path.parts)
                ),
                "mail_api_hits": hits,
                "email_field_hits": email_fields,
                "reason": (
                    "No SMTP/SendGrid/Mailgun/SES implementation, no EMAIL_* "
                    "settings, no send_mail/smtplib calls and no email model "
                    "field; registration/login/invitations do not send mail. "
                    "Mailu is only the fixed experiment component and was not "
                    "used to simulate business mail."
                ),
            },
            indent=2,
        )
        + "\n"
    )
    print(
        "[邮件] 不适用：源码中无发信实现、EMAIL_* 配置或邮箱字段；未发送测试邮件。",
        flush=True,
    )


def after_business(scene):
    account = scene.load_account()
    scene._persistent_media("business-media")
    # Native ASGI WebSocket: the receiver (a staff of this tenant) must receive
    # a message sent by another connection; a bare handshake would not pass.
    scene.check("websocket")
    print(
        "[通过] 原生 WebSocket 同租户消息投递（sender=%s, receiver=wcs-lock-probe）。"
        % account["username"],
        flush=True,
    )

    scene.exp(
        [
            "copy",
            "in",
            str(scene.experiment),
            EXPORT_SELECTOR,
            str(scene.scene / "inputs/import-check.py"),
            "/tmp/wcs-import-check.py",
        ],
        "copy-import-check",
    )
    imported = scene.execute(
        EXPORT_SELECTOR,
        ["python3", "/tmp/wcs-import-check.py", ACCOUNT, PASSWORD],
        "native-template-import",
    )
    lines = [
        line
        for line in Path(imported["stdout"]).read_text().splitlines()
        if line.strip()
    ]
    summary = json.loads(lines[-1])
    assert summary["database_rows"] == 1, summary
    evidence = scene.output / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "native-template-import.json").write_text(
        json.dumps(summary, indent=2) + "\n"
    )

    print(
        "[测试] Ground 内真实 Chromium（CDP）：自动注册对话框、分页第 2 页、"
        "API DOCS、仓库本地编辑/保存回读；外部 publish/recall 控件已移除且"
        "零请求（不是 404/本地失败）。",
        flush=True,
    )
    scene.exp(
        [
            "copy",
            "in",
            str(scene.experiment),
            "ground/ground",
            str(scene.scene / "inputs/browser.py"),
            "/workspace/browser.py",
        ],
        "copy-browser",
    )
    scene.execute(
        "ground/ground",
        ["python3", "/workspace/browser.py"],
        "browser-interaction",
    )


def main():
    print(
        "[测试] GreaterWMS：零 seed 注册、PostgreSQL、ASN 入库到库位、DN 出库到 POD、"
        "CSV/XLSX 导入、员工锁定与解锁、完整只读源码、Python+JavaScript Serena、"
        "默认 workflow 导出与失败保护、stop/up 保留、website down -v 重置、双实例隔离。",
        flush=True,
    )
    print(
        "[范围] 构建服务={}；依赖镜像={}；导出 selector={}；数据库=postgres:16-bookworm"
        "（website/website）；资源池={}，宿主端口={}；无邮件业务（不适用，附源码依据）。".format(
            ",".join(BUILD_SERVICES),
            ",".join(PULL_IMAGES),
            EXPORT_SELECTOR,
            RESOURCE_POOL,
            HOST_PORTS,
        ),
        flush=True,
    )
    print(
        "[入口] 实验保留到显式执行 uv run python {}/reset.py；失败后同样先 reset 再重跑。".format(
            SCENE
        ),
        flush=True,
    )
    scene = GreaterWmsScene(SCENE)
    mail_not_applicable(scene)
    scene.run(after_business=after_business)
    evidence = scene.output / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    scene.exp(
        [
            "copy",
            "out",
            str(scene.experiment),
            "ground/ground",
            "/workspace/results/.",
            str(evidence),
        ],
        "copy-evidence",
    )
    print(
        "[通过] GreaterWMS 全部验收。\n"
        "[容器内访问] http://website.test\n"
        f"[输出] {scene.output}\n"
        f"[释放] uv run python {scene.scene / 'reset.py'}",
        flush=True,
    )


if __name__ == "__main__":
    main()
