"""Acceptance scene for the Airsonic-Advanced adaptation.

Explicit site declaration (not inherited from the six original scenarios):

* build services: ``target`` (Spring MVC/JSP WAR on JDK 17) and ``serena``;
* dependency image: ``postgres:16-bookworm`` (the site replaces upstream HSQLDB);
* export selector: ``website/target`` (it declares io.webclonesuite.export-inputs);
* database: PostgreSQL 16, database/user ``website``;
* resource pool: 10.245.0.0/16, host ports 63000-63999 (next free block);
* business capabilities: native form login, Subsonic REST user/playlist/media
  operations, password-recovery SMTP, excluded-feature front-end removal and
  the native Actuator/PostgreSQL input export.

The export is executed with the default parameters of
``workflows/testsuite/export.py:run`` so the label discovery path is exercised
instead of a hard-coded service selector.
"""

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
sys.path.insert(0, str(SCENE.parents[1]))
from website_scene import SITE_PROFILES, WebsiteScene  # noqa: E402

BUILD_SERVICES = ("target", "serena")
DEPENDENCY_IMAGES = ("postgres:16-bookworm",)
EXPORT_SELECTOR = "website/target"
DATABASE = {"image": "postgres:16-bookworm", "name": "website", "user": "website"}
RESOURCE_POOL = "10.245.0.0/16"
HOST_PORT_RANGE = "63000-63999"

PROFILE = SITE_PROFILES["airsonic-advanced"]
assert tuple(PROFILE["build_services"]) == BUILD_SERVICES
assert tuple(PROFILE["dependency_images"]) == DEPENDENCY_IMAGES
assert PROFILE["export_selector"] == EXPORT_SELECTOR
assert PROFILE["database"] == DATABASE
assert PROFILE["ipv4_pool"] == RESOURCE_POOL
assert PROFILE["host_port_range"] == HOST_PORT_RANGE

INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
BUNDLE_FILES = ("endpoints.json", "endpoints.raw.json", "schema.json") + INITIAL_FILES


class AirsonicScene(WebsiteScene):
    def setup(self):
        super().setup()
        print("[测试] Serena 使用工作区代理生成 Maven 原生配置，保留上游镜像并直连实验内部地址。", flush=True)
        self.exp(
            [
                "copy", "in", str(self.experiment), "analysis/serena",
                str(self.scene / "inputs/check-maven-proxy.py"),
                "/tmp/check-maven-proxy.py",
            ],
            "copy-serena-proxy-check",
        )
        self.execute(
            "analysis/serena",
            ["/opt/serena/bin/python", "/tmp/check-maven-proxy.py"],
            "serena-workspace-proxy",
        )

    def _run_export_workflow(self):
        from wcs_exp.workflow_runtime import run_workflow

        print(
            "[测试] 默认参数运行 workflows/testsuite/export.py:run（不传 service）；"
            "应通过 io.webclonesuite.export-inputs 标签发现 website/target。",
            flush=True,
        )
        (self.experiment / "exports").mkdir(exist_ok=True)
        result = run_workflow(
            str(REPO / "workflows/testsuite/export.py") + ":run",
            str(self.experiment),
            str(self.work),
            {},
        )
        assert result["export"]["service"] == EXPORT_SELECTOR, result
        assert result["copy"]["service"] == EXPORT_SELECTOR, result
        destination = Path(result["endpoints_file"]).parent
        assert destination == self.experiment / "exports", destination
        return destination

    def _hashes(self, directory):
        return {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in Path(directory).iterdir()
            if path.is_file()
        }

    def _live_hashes(self, label):
        """Hash the bundle inside the container, not the normalised host copy.

        The default export workflow re-serialises endpoints.json and
        schema.json with two-space indentation after copying them out, so the
        host copy is not byte-identical to /exports. Compare the live bundle
        with itself before and after the injected failure instead.
        """
        result = self.execute(
            EXPORT_SELECTOR,
            [
                "sh",
                "-c",
                "cd /exports && sha256sum " + " ".join(BUNDLE_FILES),
            ],
            label,
        )
        hashes = {}
        for line in Path(result["stdout"]).read_text().splitlines():
            digest, name = line.split()[:2]
            hashes[name] = digest
        assert set(hashes) == set(BUNDLE_FILES), hashes
        return hashes

    def _validate_bundle(self, destination):
        missing = [name for name in BUNDLE_FILES if not (destination / name).is_file()]
        assert not missing, missing
        for name in INITIAL_FILES:
            assert (destination / name).read_bytes() == (
                REPO / "docker/websites/airsonic-advanced/input" / name
            ).read_bytes(), name
        for name, key in (
            ("endpoints.json", "endpoints"),
            ("endpoints.raw.json", "endpoints"),
            ("schema.json", "tables"),
        ):
            document = json.loads((destination / name).read_text())
            assert document[key], (name, key)
        print(
            "[通过] 五件套+raw 齐全；三份初始 JSON 与 input/ 逐字节一致。",
            flush=True,
        )

    def export(self):
        os.environ["PREFECT_HOME"] = str(self.work / "prefect")
        os.environ["PREFECT_SERVER_ANALYTICS_ENABLED"] = "false"
        os.environ["PREFECT_API_URL"] = ""
        from prefect.settings import PREFECT_API_URL
        from prefect.testing.utilities import prefect_test_harness

        with prefect_test_harness():
            environment = self.work / ".env"
            text = environment.read_text()
            if "PREFECT_API_URL=" not in text:
                environment.write_text(
                    text + "PREFECT_API_URL=" + str(PREFECT_API_URL.value()) + "\n"
                )

            destination = self._run_export_workflow()
            self._validate_bundle(destination)
            stable = self._hashes(destination)
            live = self._live_hashes("export-live-hashes")

            print(
                "[测试] 在路由生成后注入失败；旧输入包必须保持不变。",
                flush=True,
            )
            failed = self.execute(
                EXPORT_SELECTOR,
                ["sh", "-c", "WCS_EXPORT_FAIL_AFTER_ROUTES=1 sh /opt/wcs/export.sh"],
                "export-failure-injection",
                1,
            )
            assert failed["process_exit_code"] == 1, failed
            assert self._hashes(destination) == stable, (
                "failed export modified the previously copied bundle"
            )
            after_failure = self.work / "exports-after-failure"
            if after_failure.exists():
                shutil.rmtree(after_failure)
            after_failure.mkdir(parents=True)
            self.exp(
                [
                    "copy",
                    "out",
                    str(self.experiment),
                    EXPORT_SELECTOR,
                    "/exports/.",
                    str(after_failure),
                ],
                "copy-after-failure",
            )
            for name in ("endpoints.json", "endpoints.raw.json", "schema.json"):
                assert json.loads((after_failure / name).read_text()) == json.loads(
                    (destination / name).read_text()
                ), name
            for name in INITIAL_FILES:
                assert (after_failure / name).read_bytes() == (
                    destination / name
                ).read_bytes(), name
            assert self._live_hashes("export-live-hashes-after-failure") == live, (
                "failed export modified the live /exports bundle"
            )

            retry = self._run_export_workflow()
            self._validate_bundle(retry)
            assert self._hashes(retry).keys() == stable.keys()
        print(
            "[通过] 中途失败未改动旧包；完整重试后五件套与 raw 同批次交付。",
            flush=True,
        )

        evidence = self.work / "exports"
        if evidence.exists():
            shutil.rmtree(evidence)
        shutil.copytree(retry, evidence)

        self.execute("ground/ground", ["mkdir", "-p", "/workspace/export"], "export-mkdir")
        for name in BUNDLE_FILES:
            self.exp(
                [
                    "copy",
                    "in",
                    str(self.experiment),
                    "ground/ground",
                    str(evidence / name),
                    "/workspace/export/" + name,
                ],
                "export-copy-" + name,
            )
        self.exp(
            [
                "copy",
                "in",
                str(self.experiment),
                "ground/ground",
                str(REPO / "docker/websites/airsonic-advanced/scripts/endpoint-exclusions.json"),
                "/workspace/check-endpoint-exclusions.json",
            ],
            "export-copy-exclusions",
        )
        self.execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "export"],
            "export-contracts",
        )

    def run(self):
        print(
            "[测试] Airsonic-Advanced：单进程 Spring MVC/JSP + PostgreSQL 16；"
            "原生表单登录、REST 建号/角色边界、离线媒体库扫描后的搜索/流式/下载、"
            "播放列表标记、请求线程内 SMTP 密码找回、被排除功能的前端入口、"
            "完整只读源码与 Java 符号、默认 workflow 导出与 PG catalog 对照、"
            "stop/up 保留、website down -v 重置、第二实例同域名同账号隔离。",
            flush=True,
        )
        print(
            f"[声明] 构建服务={BUILD_SERVICES}；依赖镜像={DEPENDENCY_IMAGES}；"
            f"导出 selector={EXPORT_SELECTOR}；数据库={DATABASE}；"
            f"资源池={RESOURCE_POOL}，宿主端口={HOST_PORT_RANGE}。",
            flush=True,
        )
        super().run()


if __name__ == "__main__":
    AirsonicScene(SCENE).run()
