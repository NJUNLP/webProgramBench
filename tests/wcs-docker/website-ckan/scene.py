"""CKAN adaptation scene: explicit site declarations and CKAN-specific steps.

``website_scene.WebsiteScene`` only knows the six sites registered in
``SITES`` and hard-codes their build services, pulled images, export selector
and resource pool.  CKAN is declared explicitly here instead of extending
that base class silently:

* build services: ``target`` (the CKAN application image that also exports
  endpoints/schema) and ``serena``; there is no separate ``api`` service;
* pulled dependencies: the exact versions used by
  ``docker/websites/ckan/compose.yaml`` (PostgreSQL 16, Redis 7, Solr 2.11,
  DataPusher 0.0.21);
* export selector: ``website/target`` because CKAN runs in that container;
* database: PostgreSQL 16 with the main ``website`` database and the separate
  ``website_datastore`` database plus the read-only ``website_ro`` role;
* resource pool: 10.244.0.0/16 and host ports 55000-55999, which no other
  scene in this repository declares (other scenes use 53000-54999,
  58000-59999 and 60000-64999) and which stay inside the valid 1-65535
  range;
* business capabilities: native login, organizations and role changes,
  datasets, resource upload/download, DataPusher import into the DataStore,
  search, password reset and organization invitations through Mailu.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

# ``scene.py`` lives next to the entry scripts; the shared helpers live in
# ``tests/``. Both are resolved from this file so neither entry script has to
# depend on the caller's working directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dotenv import dotenv_values

from image_support import ensure_images
from website_scene import WebsiteScene
from wcs_recipe.yaml_io import dump_yaml, load_yaml

SITE = "ckan"
SITE_DIR = Path(__file__).resolve().parents[3] / "docker/websites" / SITE

BUILD_SERVICES = ("target", "serena")
PULL_IMAGES = (
    "postgres:16-bookworm",
    "redis:7-alpine",
    "ckan/ckan-solr:2.11-solr9",
    "ckan/ckan-base-datapusher:0.0.21",
)
EXPECTED_WEBSITE_SERVICES = {
    "target",
    "database",
    "solr",
    "redis",
    "datapusher",
}
EXPORT_SELECTOR = "website/target"
EXPORT_FILES = (
    "endpoints.json",
    "endpoints.raw.json",
    "endpoint-exclusions-report.json",
    "schema.json",
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
DATABASE = {
    "engine": "PostgreSQL 16",
    "image": "postgres:16-bookworm",
    "database": "website",
    "datastore_database": "website_datastore",
    "read_only_role": "website_ro",
}
# This scene uses its own resource ledger. Check host networks and listening
# ports before changing the ranges on a shared Docker daemon.
RESOURCE_POOL = "10.247.0.0/16"
HOST_PORTS = "55000-55999"
SUBNET_PREFIX = "28"
SERENA_SYMBOL = ("ckan/model/user.py", "User")


class CkanScene(WebsiteScene):
    # ``up`` starts six projects and waits for health, so its progress events
    # must be observable while it is still running. Other
    # commands are short and are only checked for the normal JSON/event pair.
    LIVE_LABELS = ("up", "up-second", "recreate-up")

    # Every ``wcs-exp`` command re-reads the whole Docker inventory before
    # reporting. The daemon is shared with other work copies that create and
    # remove containers concurrently, and a single disappeared object makes
    # the inventory incomplete even though the command itself succeeded.
    # Retry only that transient condition, and only a bounded number of times.
    TRANSIENT_ERRORS = ("incomplete_docker_observation",)
    ATTEMPTS = 3

    def cli(self, module, args, label, expected=0):
        import threading
        import time

        attempts = 0
        while True:
            attempts += 1
            try:
                if label in self.LIVE_LABELS:
                    return self._cli_with_live_watch(
                        module, args, label, expected, threading, time
                    )
                return super().cli(module, args, label, expected)
            except RuntimeError as error:
                transient = any(
                    code in str(error) for code in self.TRANSIENT_ERRORS
                )
                if not transient or attempts >= self.ATTEMPTS:
                    raise
                print(
                    "[重试] {}：Docker 清单被并发的容器增删打断"
                    "（{}），第 {}/{} 次重试。".format(
                        label,
                        next(
                            code
                            for code in self.TRANSIENT_ERRORS
                            if code in str(error)
                        ),
                        attempts,
                        self.ATTEMPTS,
                    ),
                    flush=True,
                )
                time.sleep(5)

    def _cli_with_live_watch(self, module, args, label, expected, threading, time):
        observed = {}

        stopped = threading.Event()

        def watch():
            while not stopped.wait(0.05):
                events = self.output / (label + ".events.jsonl")
                result_file = self.output / (label + ".json")
                if not events.exists() or result_file.exists():
                    continue
                try:
                    rows = [
                        json.loads(line)
                        for line in events.read_text().splitlines()
                        if line
                    ]
                except (ValueError, OSError):
                    continue
                progress = [
                    row for row in rows if row.get("type") == "wcs.command.progress"
                ]
                if progress:
                    observed.update(
                        progress_visible_before_result=True,
                        event_count=len(rows),
                        first_phase=progress[0].get("data", {}).get("phase"),
                        observed_at=time.time(),
                    )
                    return

        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        try:
            result = super().cli(module, args, label, expected)
        finally:
            stopped.set()
            thread.join()
        assert observed, (
            "no progress event was visible while {} was still running".format(
                label
            )
        )
        (self.output / (label + "-live-observation.json")).write_text(
            json.dumps(observed, indent=2) + "\n"
        )
        print(
            "[通过] {} 的进度事件在命令结束前可见（前 {} 条事件，phase={}）。".format(
                label, observed["event_count"], observed["first_phase"]
            ),
            flush=True,
        )
        return result

    def setup(self):
        if self.work.exists():
            raise RuntimeError(
                f"请先执行 uv run python {self.scene / 'reset.py'}"
            )
        shared = self.repo / "docker/shared"
        build = SITE_DIR / "compose.build.yaml"
        builds = [(shared / "compose.build.yaml", s) for s in ("coredns", "vnc")]
        builds += [
            (shared / "mailu/compose.build.yaml", s)
            for s in ("mail", "resolver", "admin", "imap", "smtp")
        ]
        builds += [(self.repo / "docker/ground/compose.build.yaml", "ground")]
        builds += [(build, service) for service in BUILD_SERVICES]
        proxy = dotenv_values(self.repo / ".env").get("WCS_PROXY_URL")
        native_proxy = (
            {
                key: proxy
                for key in (
                    "HTTP_PROXY",
                    "HTTPS_PROXY",
                    "http_proxy",
                    "https_proxy",
                )
            }
            if proxy
            else {}
        )
        with patch.dict(os.environ, native_proxy):
            ensure_images(self.scene, builds, pulls=list(PULL_IMAGES))
        self.work.mkdir(parents=True)
        # Isolated ledger, pool and host ports for this scene only.
        (self.work / ".env").write_text(
            "WCS_RESOURCE_STATE_DIR=./state\n"
            f"WCS_RESOURCE_IPV4_POOLS={RESOURCE_POOL}\n"
            f"WCS_RESOURCE_HOST_PORT_RANGES={HOST_PORTS}\n"
            f"WCS_RESOURCE_DEFAULT_SUBNET_PREFIX={SUBNET_PREFIX}\n"
        )
        if proxy:
            with (self.work / ".env").open("a") as stream:
                stream.write(f"WCS_PROXY_URL={proxy}\n")
        source = self.repo / "experiments/testsuite" / SITE / "adapt.yaml"
        recipe = load_yaml(source)
        for group, fragments in recipe["projects"].items():
            recipe["projects"][group] = [
                str((source.parent / fragment).resolve())
                for fragment in fragments
            ]
        recipe.pop("providers", None)
        prepared = self.work / "experiment.yaml"
        prepared.write_text(dump_yaml(recipe))
        self.cli(
            "wcs_recipe.cli",
            ["assemble", str(prepared), "-dest", str(self.work / "assembled")],
            "assemble",
        )
        self.cli(
            "wcs_resource_manager",
            [
                "compose",
                "render",
                str(self.work / "assembled"),
                "-dest",
                str(self.experiment),
            ],
            "render",
        )
        services = self._website_services()
        assert services == EXPECTED_WEBSITE_SERVICES, services
        self.exp(["up", str(self.experiment)], "up")

    def _website_services(self):
        document = load_yaml(self.experiment / "website.compose.yaml")
        return set(document.get("services", {}))

    def source(self, label="source"):
        super().source(label)
        result = self.execute(
            "analysis/serena",
            ["cat", "/opt/wcs/serena-probe.json"],
            f"{label}-build-receipt",
        )
        receipt = json.loads(Path(result["stdout"]).read_text())
        relative_path, symbol = SERENA_SYMBOL
        expected = hashlib.sha256(
            (SITE_DIR / "src" / relative_path).read_bytes()
        ).hexdigest()
        assert receipt["project_root"] == "/source", receipt
        assert receipt["indexed_files"] > 0, receipt
        assert any("cache" in item for item in receipt["cache_files"]), receipt
        assert receipt["symbol"] == symbol, receipt
        assert receipt["source_sha256"] == expected, receipt
        print(
            "[通过] Serena 构建回执：{} 个源文件已索引，{} 的 sha256 与当前源码一致。".format(
                receipt["indexed_files"], relative_path
            ),
            flush=True,
        )

    def export(self):
        super().export()
        destination = self.work / "exports"
        for name in EXPORT_FILES:
            assert (destination / name).is_file(), name
        rules = json.loads(
            (SITE_DIR / "scripts/endpoint-exclusions.json").read_text()
        )
        report = json.loads(
            (destination / "endpoint-exclusions-report.json").read_text()
        )
        assert len(report["rules"]) == len(rules), report
        for rule, row in zip(rules, report["rules"]):
            assert row["matched_endpoints"] >= 1, (rule["path"], row)
            assert row["removed_methods"] >= 1, (rule["path"], row)
        assert report["filtered_endpoints"] == len(
            json.loads((destination / "endpoints.json").read_text())[
                "endpoints"
            ]
        ), report
        before = self._container_hashes("export-hashes-before")
        before_entries = self._staging_entries("export-staging-before")
        # Failure protection: an injected failure after the route stage must
        # leave the previous validated batch byte-identical and consumable.
        self.execute(
            EXPORT_SELECTOR,
            [
                "sh",
                "-c",
                "WCS_EXPORT_FAIL_AFTER_ROUTES=1 sh /opt/wcs/export.sh",
            ],
            "export-failure",
            expected=1,
        )
        assert self._container_hashes("export-hashes-after") == before, (
            "failed export changed the batch"
        )
        after_entries = self._staging_entries("export-staging-after")
        # ``current`` must still point at the only batch directory and the
        # failed run must not leave ``next.*``/``batch.*`` staging directories.
        assert after_entries == before_entries, (before_entries, after_entries)
        assert "current" in after_entries, after_entries
        assert not [entry for entry in after_entries if entry.startswith("next.")], (
            after_entries
        )
        # A retry must produce a complete batch from the same staging process.
        self.execute(
            EXPORT_SELECTOR, ["sh", "/opt/wcs/export.sh"], "export-retry"
        )
        retry = self.work / "exports-retry"
        retry.mkdir(exist_ok=True)
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                EXPORT_SELECTOR,
                "/exports/.",
                str(retry),
            ],
            "copy-metadata-retry",
        )
        first_routes = self._route_set(destination / "endpoints.json")
        second_routes = self._route_set(retry / "endpoints.json")
        assert first_routes == second_routes
        first_tables = self._table_set(destination / "schema.json")
        assert first_tables == self._table_set(retry / "schema.json")
        for name in (
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        ):
            assert (destination / name).read_bytes() == (retry / name).read_bytes()
        # The schema/route inventory is compared with the live PostgreSQL
        # catalog from Ground (the database-inspect fragment puts `database`
        # on the hub network).
        self.execute(
            "ground/ground",
            ["mkdir", "-p", "/workspace/exports"],
            "make-exports-dir",
        )
        for name in (
            "schema.json",
            "endpoints.json",
            "endpoints.raw.json",
            "endpoint-exclusions-report.json",
        ):
            self.exp(
                [
                    "copy",
                    "in",
                    str(self.experiment),
                    "ground/ground",
                    str(destination / name),
                    f"/workspace/exports/{name}",
                ],
                "copy-export-" + name.replace(".", "-"),
            )
        self.exp(
            [
                "copy",
                "in",
                str(self.experiment),
                "ground/ground",
                str(SITE_DIR / "scripts/endpoint-exclusions.json"),
                "/workspace/exports/endpoint-exclusions.json",
            ],
            "copy-export-exclusions",
        )
        self.check("export")

    def _staging_entries(self, label):
        result = self.execute(
            EXPORT_SELECTOR,
            ["sh", "-c", "ls -1 /var/lib/wcs-exports"],
            label,
        )
        return set(Path(result["stdout"]).read_text().split())

    def _container_hashes(self, label):
        result = self.execute(
            EXPORT_SELECTOR,
            ["sha256sum", *[f"/exports/{name}" for name in EXPORT_FILES]],
            label,
        )
        hashes = {}
        for line in Path(result["stdout"]).read_text().splitlines():
            digest, path = line.split()
            hashes[path.rsplit("/", 1)[-1]] = digest
        assert set(hashes) == set(EXPORT_FILES), hashes
        return hashes

    @staticmethod
    def _route_set(path):
        return {
            (row["path"], tuple(sorted(row["methods"])))
            for row in json.loads(path.read_text())["endpoints"]
        }

    @staticmethod
    def _table_set(path):
        return {table["name"] for table in json.loads(path.read_text())["tables"]}

    def run(self, *, after_business=None):
        print(
            "[测试] CKAN 2.11.5：源码与 Serena、DNS/数据库/DataStore 权限、"
            "原生登录与角色、组织/数据集/上传/DataPusher/搜索、邮件重置与邀请、"
            "浏览器入口、原生导出与失败保护、stop/up 保留、website down -v 重置、"
            "同域名第二实例隔离。",
            flush=True,
        )
        print(
            "[范围] 构建服务={}；依赖镜像={}；导出 selector={}；"
            "数据库={}（DataStore 库 {}，只读角色 {}）；资源池={}，宿主端口={}。".format(
                ",".join(BUILD_SERVICES),
                ",".join(PULL_IMAGES),
                EXPORT_SELECTOR,
                DATABASE["database"],
                DATABASE["datastore_database"],
                DATABASE["read_only_role"],
                RESOURCE_POOL,
                HOST_PORTS,
            ),
            flush=True,
        )
        print(
            "[入口] 实验保留到显式执行 uv run python {}/reset.py；"
            "失败后同样先 reset 再重跑。".format(self.scene),
            flush=True,
        )
        self.setup()
        try:
            for source, name in (
                (self.repo / "tests/website_checks.py", "website_checks.py"),
                (self.scene / "inputs/check.py", "check.py"),
                (SITE_DIR / "serena/probe.json", "probe.json"),
            ):
                self.exp(
                    [
                        "copy",
                        "in",
                        str(self.experiment),
                        "ground/ground",
                        str(source),
                        f"/workspace/{name}",
                    ],
                    "copy-" + name.replace(".", "-"),
                )
            self.source()
            for mode in ("network", "business", "serena"):
                self.check(mode)
            if after_business:
                after_business(self)
            self.export()
            self.isolation()
            self.exp(["stop", str(self.experiment)], "stop")
            self.exp(["up", str(self.experiment)], "resume")
            self.check("persistent")
            self.recreate()
            self.check("serena")
            print(
                f"[通过] CKAN 全部验收；释放环境请执行 uv run python {self.scene / 'reset.py'}",
                flush=True,
            )
        finally:
            self.logs()
