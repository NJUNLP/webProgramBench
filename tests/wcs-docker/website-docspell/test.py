from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from support import DocspellScene


def after_business(scene):
    # Mail is checked by comparing message uids before/after the native trigger;
    # the share URL is then opened in the real browser below.
    scene.check("mail")
    # A real WebSocket event from the restserver while an upload is submitted.
    scene.check("websocket")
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
        "ground/ground", ["python3", "/workspace/browser.py"], "browser-ui"
    )
    # Real statuses for the excluded API groups: 404, except addonrunconfig,
    # which stays reachable with 200 and is recorded as such.
    scene.check("exclusions")


if __name__ == "__main__":
    print(
        """
[测试] Docspell 真实适配验收
覆盖：
  * 源码构建的 target(restserver)+worker(joex)+PostgreSQL 16+unoserver 拓扑；
  * 零 seed：首注册创建 collective+user，第二成员、第二 collective、CRUD；
  * 上传后 joex 异步终态、文本抽取、预览与 PostgreSQL FTS 搜索；
  * 原生 SMTP/share 邮件，只接受本次新增邮件并在 Chromium 打开其中的分享链接；
  * 被排除接口的真实状态，以及保留的 Manage Data / Item Detail / 直接 URL；
  * WebSocket 真实服务端任务事件；
  * 默认导出 workflow 的 target 标签发现、整包原子发布失败边界与 schema 对照；
  * stop/up 持久化、仅 website down -v 的零 seed 重建、第二实例同域名同账号隔离；
  * Scala 与 Elm 两种语言的运行期 MCP find_symbol 与只读 /source 对照。
预期：所有断言通过并打印实际命令的人工输出与 JSON/event 结果；失败时返回非零。
""",
        flush=True,
    )
    scene = DocspellScene(Path(__file__).parent)
    try:
        scene.run(after_business=after_business)
    finally:
        print(
            f"[清理入口] 环境保留至显式释放：uv run python {scene.scene / 'reset.py'}",
            flush=True,
        )
