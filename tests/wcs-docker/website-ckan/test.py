"""Build missing images and exercise a real CKAN experiment.

    uv run python tests/wcs-docker/website-ckan/test.py

The scene declarations (build services, pulled images, export selector,
database shape, resource pool) live in ``scene.py``; this entry point adds the
steps that belong to this site's acceptance scope:

* browser evidence for the excluded features: DOM, screenshot and a Chrome net
  log proving that no Gravatar or excluded endpoint is requested;
* an independent route-inventory audit inside the CKAN container, re-derived
  from the core action modules and every ``IActions`` plugin implementation
  instead of the populated ``ckan.logic._actions`` cache;
* a second experiment rendered from the same assembled definition, with the
  same ``website.test`` domain and the same seeded account, proving that the
  two instances stay isolated in both directions.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE))
sys.path.insert(0, str(SCENE.parents[2]))

from scene import EXPORT_SELECTOR, CkanScene  # noqa: E402


def run_ground(scene, directory, mode, label):
    return scene.exp(
        [
            "exec",
            str(directory),
            "ground/ground",
            "--",
            "python3",
            "/workspace/check.py",
            mode,
        ],
        label,
    )


def copy_inputs(scene, directory, label):
    for source, destination in (
        (scene.repo / "tests/website_checks.py", "/workspace/website_checks.py"),
        (scene.scene / "inputs/check.py", "/workspace/check.py"),
        (
            scene.repo / "docker/websites/ckan/serena/probe.json",
            "/workspace/probe.json",
        ),
    ):
        scene.exp(
            ["copy", "in", str(directory), "ground/ground", str(source), destination],
            f"{label}-{source.stem}",
        )


class CkanAcceptanceScene(CkanScene):
    def after_business(self):
        print(
            "[测试] 被排除功能与外部依赖的浏览器验收：/testing/primer、/util/redirect、"
            "collaborators 路由、activity/harvest 页面，以及 gravatar.com 请求数为 0。",
            flush=True,
        )
        self.check("excluded")

    def export(self):
        super().export()
        print(
            "[测试] 用第二种原生事实源独立对照：core 模块 + IActions 插件注册表 "
            "与 url_map 全量 dump。",
            flush=True,
        )
        destination = self.work / "exports"
        for source, target in (
            (self.scene / "inputs/audit.py", "/tmp/wcs-audit.py"),
            (destination / "endpoints.raw.json", "/tmp/endpoints.raw.json"),
        ):
            self.exp(
                [
                    "copy",
                    "in",
                    str(self.experiment),
                    EXPORT_SELECTOR,
                    str(source),
                    target,
                ],
                "copy-" + Path(target).stem,
            )
        self.execute(
            EXPORT_SELECTOR,
            [
                "python3",
                "/tmp/wcs-audit.py",
                "/tmp/endpoints.raw.json",
                "/tmp/wcs-audit.json",
            ],
            "independent-audit",
        )
        # The application can log to stdout, so the summary is read from the
        # file the audit writes rather than parsed out of the command output.
        report = self.work / "wcs-audit.json"
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                EXPORT_SELECTOR,
                "/tmp/wcs-audit.json",
                str(report),
            ],
            "copy-independent-audit",
        )
        summary = json.loads(report.read_text())
        assert summary["actions_via_iactions"] > 0
        assert summary["actions_from_core_modules"] > 0
        assert summary["actions_total"] > summary["actions_via_iactions"]
        assert summary["url_map_rules"] > 0
        print(
            "[通过] 独立对照：{} 个 action（core {} + 插件 {}）、{} 条原生路由、"
            "{} 条归一化路径与导出完全一致。".format(
                summary["actions_total"],
                summary["actions_from_core_modules"],
                summary["actions_via_iactions"],
                summary["url_map_rules"],
                summary["normalized_paths"],
            ),
            flush=True,
        )

    def isolation(self):
        print(
            "[测试] 同一 assembled 渲染第二实例：同域名 website.test、同账号 wcs_owner "
            "同时运行，两边的组织、数据集、用户与 DataStore 表互不可见。",
            flush=True,
        )
        other = self.work / "second"
        self.cli(
            "wcs_resource_manager",
            ["compose", "render", str(self.work / "assembled"), "-dest", str(other)],
            "render-second",
        )
        self.exp(["up", str(other)], "up-second")
        copy_inputs(self, other, "second-copy")
        run_ground(self, other, "isolation", "second-isolation")

        peer = self.work / "peer.json"
        self.exp(
            [
                "copy",
                "out",
                str(other),
                "ground/ground",
                "/workspace/results/isolation.json",
                str(peer),
            ],
            "copy-peer-result",
        )
        self.exp(
            [
                "copy",
                "in",
                str(self.experiment),
                "ground/ground",
                str(peer),
                "/workspace/peer.json",
            ],
            "copy-peer-into-first",
        )
        run_ground(self, self.experiment, "isolated", "first-instance-isolation")
        self.exp(["destroy", str(other)], "destroy-second")
        self.check("persistent")


def main():
    scene = CkanAcceptanceScene(SCENE)
    scene.run(after_business=lambda current: current.after_business())
    evidence = scene.output / "evidence"
    evidence.mkdir(exist_ok=True)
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
        "[通过] CKAN 全部验收。\n"
        "[容器内访问] http://website.test\n"
        f"[输出] {scene.output}\n"
        f"[释放] uv run python {scene.scene / 'reset.py'}",
        flush=True,
    )


if __name__ == "__main__":
    main()
