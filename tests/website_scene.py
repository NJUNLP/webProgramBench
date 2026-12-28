"""Common mechanics for independently resettable website adaptation scenes."""

import json
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from dotenv import dotenv_values
from wcs_cli import load_settings

from image_support import ensure_images
from workspace_support import cli
from source_support import verify_source
from wcs_recipe.yaml_io import dump_yaml, load_yaml
from wcs_resource_manager.connection import docker_connection

SITE_PROFILES = {
    "kolibri": {"ipv4_pool": "10.236.0.0/16", "host_port_range": "58000-58999"},
    "airsonic-advanced": {
        "build_services": ("target", "serena"),
        "dependency_images": ("postgres:16-bookworm",),
        "export_selector": "website/target",
        "database": {
            "image": "postgres:16-bookworm",
            "name": "website",
            "user": "website",
        },
        "ipv4_pool": "10.245.0.0/16",
        "host_port_range": "63000-63999",
    },
    "ghostfolio": {
        "build_services": ("target", "serena"),
        "dependency_images": ("postgres:16-bookworm", "redis:7.4-alpine"),
        "export_selector": "website/target",
        "database": {
            "image": "postgres:16-bookworm",
            "name": "website",
            "user": "website",
        },
        "ipv4_pool": "10.251.0.0/16",
        "host_port_range": "65000-65499",
    },
}


class WebsiteScene:
    # Explicit per-site declaration. Subclasses override these instead of
    # silently inheriting a default that would be wrong for the site.
    BUILD_SERVICES = ("target", "serena")
    DEPENDENCY_IMAGES = ("postgres:16-bookworm",)
    EXPORT_SELECTOR = "website/target"
    RECIPE_NAME = "adapt.yaml"

    def __init__(self, scene):
        self.scene = Path(scene).resolve()
        self.site = self.scene.name.removeprefix("website-")
        self.repo = self.scene.parents[2]
        self.output = self.scene / "output"
        self.work = self.output / "run"
        self.experiment = self.work / "experiment"

    def build_services(self):
        return tuple(
            SITE_PROFILES.get(self.site, {}).get("build_services", self.BUILD_SERVICES)
        )

    def dependency_images(self):
        return list(
            SITE_PROFILES.get(self.site, {}).get(
                "dependency_images", self.DEPENDENCY_IMAGES
            )
        )

    def export_selector(self):
        return SITE_PROFILES.get(self.site, {}).get("export_selector", self.EXPORT_SELECTOR)

    def banner(self):
        return (
            f"{self.site}: 源码构建、DNS、初始权限、业务 CRUD、邮件、浏览器、"
            "Serena、原生导出、网站独立重置。"
        )

    def cli(self, module, args, label, expected=0):
        return cli(self.scene, module, args, label, expected, cwd=self.work)["data"]

    def exp(self, args, label, expected=0):
        return self.cli("wcs_exp", args, label, expected)

    def execute(self, service, args, label, expected=0):
        try:
            result = self.exp(
                ["exec", str(self.experiment), service, "--", *args], label, expected
            )
        except RuntimeError:
            data = (
                json.loads((self.output / f"{label}.json").read_text()).get("data")
                or {}
            )
            for name in ("stdout", "stderr"):
                if data.get(name) and Path(data[name]).exists():
                    print(Path(data[name]).read_text(), end="", flush=True)
            raise
        for name in ("stdout", "stderr"):
            if result.get(name):
                print(Path(result[name]).read_text(), end="", flush=True)
        return result

    def setup(self):
        if self.work.exists():
            raise RuntimeError(f"请先执行 uv run python {self.scene / 'reset.py'}")
        shared = self.repo / "docker/shared"
        build = self.repo / "docker/websites" / self.site / "compose.build.yaml"
        builds = [(shared / "compose.build.yaml", s) for s in ("coredns", "vnc")]
        builds += [
            (shared / "mailu/compose.build.yaml", s)
            for s in ("mail", "resolver", "admin", "imap", "smtp")
        ]
        builds += [(self.repo / "docker/ground/compose.build.yaml", "ground")]
        profile = SITE_PROFILES.get(self.site, {})
        builds += [(build, s) for s in self.build_services()]
        proxy = dotenv_values(self.repo / ".env").get("WCS_PROXY_URL")
        native_proxy = (
            {
                k: proxy
                for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
            }
            if proxy
            else {}
        )
        with patch.dict(os.environ, native_proxy):
            ensure_images(
                self.scene,
                builds,
                pulls=self.dependency_images(),
            )
        self.work.mkdir(parents=True)
        pool = profile["ipv4_pool"]
        ports = profile["host_port_range"]
        (self.work / ".env").write_text(
            f"WCS_RESOURCE_STATE_DIR=./state\nWCS_RESOURCE_IPV4_POOLS={pool}\nWCS_RESOURCE_HOST_PORT_RANGES={ports}\nWCS_RESOURCE_DEFAULT_SUBNET_PREFIX=28\n"
        )
        if proxy:
            with (self.work / ".env").open("a") as f:
                f.write(f"WCS_PROXY_URL={proxy}\n")
        source = self.repo / "experiments/testsuite" / self.site / self.RECIPE_NAME
        recipe = load_yaml(source)
        for group, fragments in recipe["projects"].items():
            recipe["projects"][group] = [
                str((source.parent / f).resolve()) for f in fragments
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
        self.exp(["up", str(self.experiment)], "up")

    def logs(self):
        render = self.output / "render.json"
        if not render.exists():
            return
        projects = json.loads(render.read_text()).get("data", {}).get("projects", [])
        folder = self.output / "containers"
        folder.mkdir(exist_ok=True, parents=True)
        with closing(docker_connection().client()) as client:
            for project in projects:
                for c in client.containers.list(
                    all=True,
                    filters={"label": f"com.docker.compose.project={project['name']}"},
                ):
                    (folder / f"{c.name}.log").write_bytes(c.logs(timestamps=True))

    def source(self, label="source"):
        verify_source(
            self.scene,
            self.experiment,
            self.execute,
            self.exp,
            "analysis/serena",
            label=label,
        )

    def check(self, mode):
        self.execute("ground/ground", ["python3", "/workspace/check.py", mode], mode)

    def export(self):
        service = self.export_selector()
        self.execute(service, ["sh", "/opt/wcs/export.sh"], "export-metadata")
        destination = self.work / "exports"
        destination.mkdir(exist_ok=True)
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                service,
                "/exports/.",
                str(destination),
            ],
            "copy-metadata",
        )
        site = self.repo / "docker/websites" / self.site
        for name in (
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        ):
            assert (destination / name).read_bytes() == (
                site / "input" / name
            ).read_bytes()
        routes = json.loads((destination / "endpoints.json").read_text())["endpoints"]
        raw = json.loads((destination / "endpoints.raw.json").read_text())["endpoints"]
        tables = json.loads((destination / "schema.json").read_text())["tables"]
        assert routes and tables
        assert all(row["path"].startswith("/") and row["methods"] for row in routes)
        import fnmatch

        for rule in json.loads((site / "scripts/endpoint-exclusions.json").read_text()):
            for row in routes:
                if fnmatch.fnmatchcase(row["path"], rule["path"]):
                    assert "methods" in rule
                    assert not set(row["methods"]) & set(rule["methods"])
        for row in routes:
            assert any(
                all(
                    value == original.get(key)
                    for key, value in row.items()
                    if key not in ("methods", "path")
                )
                for original in raw
            )
        print(
            f"[通过] {self.site}: {len(routes)} 条原生路由，{len(tables)} 张表，三份初始快照一致。",
            flush=True,
        )

    def recreate(self):
        print(
            "[测试] 仅重建 website；其他 project、Hub 和 Serena 索引必须保留。",
            flush=True,
        )

        def snapshot(client):
            return {
                c.name: (c.id, c.attrs["State"]["StartedAt"])
                for group, project in self.projects().items()
                if group != "website"
                for c in client.containers.list(
                    filters={"label": f"com.docker.compose.project={project}"}
                )
            }

        with closing(docker_connection().client()) as client:
            before = snapshot(client)
        subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                str(self.experiment / "website.compose.yaml"),
                "down",
                "-v",
            ],
            check=True,
        )
        self.exp(["up", str(self.experiment)], "recreate-up")
        with closing(docker_connection().client()) as client:
            assert snapshot(client) == before
        self.check("fresh")
        self.source("recreated-source")

    def isolation(self):
        print(
            "[测试] 同一 assembled 同时启动第二实例；同域名、同初始账号，业务数据相互隔离。",
            flush=True,
        )
        other = self.work / "second"
        self.cli(
            "wcs_resource_manager",
            ["compose", "render", str(self.work / "assembled"), "-dest", str(other)],
            "render-second",
        )
        self.exp(["up", str(other)], "up-second")
        for source in (
            self.repo / "tests/website_checks.py",
            self.scene / "inputs/check.py",
        ):
            self.exp(
                [
                    "copy",
                    "in",
                    str(other),
                    "ground/ground",
                    str(source),
                    "/workspace/" + source.name,
                ],
                "second-copy-" + source.stem,
            )
        self.exp(
            [
                "exec",
                str(other),
                "ground/ground",
                "--",
                "python3",
                "/workspace/check.py",
                "fresh",
            ],
            "second-fresh",
        )
        self.check("persistent")

    def projects(self):
        return {
            p["group"]: p["name"]
            for p in json.loads((self.output / "render.json").read_text())["data"][
                "projects"
            ]
        }

    def reset(self, force=False, keep_output=False):
        other = self.work / "second"
        if (other / "experiment.yaml").exists():
            self.exp(["destroy", str(other)], "reset-second")
        if (self.experiment / "experiment.yaml").exists():
            self.logs()
            projects = self.projects()
            result = self.exp(["destroy", str(self.experiment)], "reset-destroy")
            assert result["reservation_state"] == "released"
            with closing(docker_connection().client()) as client:
                for project in projects.values():
                    filters = {"label": f"com.docker.compose.project={project}"}
                    assert not client.containers.list(all=True, filters=filters)
                    assert not client.networks.list(filters=filters)
                    assert not client.volumes.list(filters=filters)
            with sqlite3.connect(
                f"file:{load_settings(self.work).path('WCS_RESOURCE_STATE_DIR') / 'ledger.sqlite3'}?mode=ro", uri=True
            ) as ledger:
                assert ledger.execute(
                    'SELECT count(*) FROM borrowings WHERE workspace IN (?, ?)',
                    (str(self.experiment.resolve()), str(other.resolve())),
                ).fetchone() == (0,)
        if force:
            print(
                "[镜像保留] website/Serena 是产品镜像，其余均为产品镜像或拉取依赖；本场景无测试专用镜像。",
                flush=True,
            )
        if self.output.exists() and not keep_output:
            shutil.rmtree(self.output)
        print(f"[复位完成] {self.scene}", flush=True)

    def run(self, *, after_business=None):
        print(f"[测试] {self.banner()}", flush=True)
        self.setup()
        try:
            self.exp(
                [
                    "copy",
                    "in",
                    str(self.experiment),
                    "ground/ground",
                    str(self.repo / "tests/website_checks.py"),
                    "/workspace/website_checks.py",
                ],
                "copy-http-helpers",
            )
            self.exp(
                [
                    "copy",
                    "in",
                    str(self.experiment),
                    "ground/ground",
                    str(self.scene / "inputs/check.py"),
                    "/workspace/check.py",
                ],
                "copy-check",
            )
            probe = self.repo / "docker/websites" / self.site / "serena/probe.json"
            self.exp(
                [
                    "copy",
                    "in",
                    str(self.experiment),
                    "ground/ground",
                    str(probe),
                    "/workspace/probe.json",
                ],
                "copy-probe",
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
                f"[通过] {self.site} 全部验收；释放环境请执行 uv run python {self.scene / 'reset.py'}",
                flush=True,
            )
        finally:
            self.logs()
