"""Docspell acceptance scene.

Everything here is specific to this site:

* build services: ``target`` (also used by ``worker``), ``serena`` and the
  ``unoserver`` sidecar declared in ``docker/websites/docspell/compose.build.yaml``;
* pulled dependency image: ``postgres:16-bookworm`` (the only business database);
* export service: only ``target`` carries ``io.webclonesuite.export-inputs``
  (the worker is deliberately unlabelled); acceptance runs the default
  workflow without a ``service`` parameter and uses ``website/target`` only
  for direct container diagnostics;
* resource settings: shared repository .env pools and global ledger;
* a scene-owned Prefect server/worker so the default
  ``workflows/testsuite/export.py:run`` entrypoint (without a service parameter)
  can be exercised through label discovery.

No other site's constants are inherited: the base class currently registers only
six non-Docspell sites and its export check cannot express the Docspell bundle.
"""

import hashlib
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx
import psutil
from dotenv import dotenv_values

from image_support import ensure_images
from wcs_cli import load_settings
from wcs_exp.prefect_config import client as prefect_client
from wcs_exp.prefect_config import prefect_context, subprocess_environment
from wcs_recipe.yaml_io import dump_yaml, load_yaml
from wcs_resource_manager.connection import docker_connection
from website_scene import WebsiteScene
from workspace_support import workspace_settings, write_workspace_settings, available_local_port

SITE = "docspell"
BUILD_SERVICES = ("target", "serena", "unoserver")
PULLS = ("postgres:16-bookworm",)
EXPORT_SELECTOR = "website/target"
EXPORT_LABEL = "io.webclonesuite.export-inputs"

PREFECT_PORT = None
PREFECT_POOL = "wcs-docspell"

INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
BUNDLE_FILES = (
    "endpoints.json",
    "endpoints.raw.json",
    "schema.json",
    *INITIAL_FILES,
    "endpoint-exclusions-report.json",
    "native-coverage.json",
    "native-generation.log",
    "verified-routes.json",
    "openapi.native.yml",
    "bundle.json",
)


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _dir_hashes(folder):
    return {
        path.name: (path.stat().st_size, _sha256(path))
        for path in sorted(Path(folder).iterdir())
        if path.is_file()
    }


class DocspellScene(WebsiteScene):
    # ``wcs-exp`` pins a complete Docker inventory before acting. On this shared
    # host other experiments create/remove containers while the inventory is
    # collected, so the command can report incomplete_docker_observation even
    # though the operation itself is retryable. Retry only that exact code.
    EXP_ATTEMPTS = 4
    EXP_RETRY_CODE = "incomplete_docker_observation"
    EXP_RETRY_DELAY = 10

    # -- commands --------------------------------------------------------

    def exp(self, args, label, expected=0):
        for attempt in range(1, self.EXP_ATTEMPTS + 1):
            if attempt > 1:
                # The live-progress watcher requires that no result file exists
                # while the command runs. A previous attempt has left one, so
                # remove that attempt's stale envelope and event stream.
                for suffix in (".json", ".events.jsonl"):
                    (self.output / f"{label}{suffix}").unlink(missing_ok=True)
            try:
                result = super().exp(args, label, expected)
            except RuntimeError:
                if attempt == self.EXP_ATTEMPTS or not self._transient(label):
                    raise
            else:
                # Failure-injection commands intentionally exit non-zero, and
                # the inventory error may accompany that same exit code. The
                # envelope is the authority, not the exit status alone.
                if not self._transient(label):
                    return result
                if attempt == self.EXP_ATTEMPTS:
                    raise RuntimeError(
                        f"{label}: Docker inventory stayed incomplete after "
                        f"{self.EXP_ATTEMPTS} attempts"
                    )
            print(
                f"[重试] {label}: Docker 清单被并发实验打断，"
                f"{self.EXP_RETRY_DELAY}s 后重试（{attempt}/{self.EXP_ATTEMPTS - 1}）",
                flush=True,
            )
            time.sleep(self.EXP_RETRY_DELAY)

    def _transient(self, label):
        try:
            document = json.loads((self.output / f"{label}.json").read_text())
        except (OSError, ValueError):
            return False
        return any(
            error.get("code") == self.EXP_RETRY_CODE
            for error in document.get("errors") or []
        )

    def cli(self, module, args, label, expected=0):
        if label not in ("up", "up-second", "business", "browser-ui"):
            return super().cli(module, args, label, expected)
        import threading

        observed = {}
        stopped = threading.Event()

        def watch():
            while not stopped.wait(0.02):
                events = self.output / f"{label}.events.jsonl"
                result = self.output / f"{label}.json"
                if events.exists() and not result.exists():
                    try:
                        rows = [
                            json.loads(line)
                            for line in events.read_text().splitlines()
                        ]
                    except (ValueError, OSError):
                        continue
                    if any(row.get("type") == "wcs.command.progress" for row in rows):
                        observed.update(
                            progress_visible_before_result=True,
                            event_count=len(rows),
                        )
                        return

        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        try:
            result = super().cli(module, args, label, expected)
        finally:
            stopped.set()
            thread.join()
        assert observed, f"{label}: no live progress event was observable before the result"
        (self.output / f"{label}-live-observation.json").write_text(
            json.dumps(observed, indent=2) + "\n"
        )
        return result

    # -- environment -----------------------------------------------------


    def setup(self):
        if self.work.exists():
            raise RuntimeError(f"请先执行 uv run python {self.scene / 'reset.py'}")
        shared = self.repo / "docker/shared"
        build = self.repo / "docker/websites" / SITE / "compose.build.yaml"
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
                for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
            }
            if proxy
            else {}
        )
        with patch.dict(os.environ, native_proxy):
            ensure_images(self.scene, builds, pulls=list(PULLS))
        self.work.mkdir(parents=True)
        global PREFECT_PORT
        PREFECT_PORT = available_local_port()
        write_workspace_settings(self.repo, self.work, {
            "PREFECT_HOME": str(self.work / "prefect"),
            "PREFECT_SERVER_API_HOST": "127.0.0.1",
            "PREFECT_SERVER_API_PORT": str(PREFECT_PORT),
            "PREFECT_API_URL": f"http://127.0.0.1:{PREFECT_PORT}/api",
            "WCS_PREFECT_WORK_POOL": PREFECT_POOL,
        })
        source = self.repo / "experiments/testsuite" / SITE / "adapt.yaml"
        recipe = load_yaml(source)
        for group, fragments in recipe["projects"].items():
            recipe["projects"][group] = [
                str((source.parent / fragment).resolve()) for fragment in fragments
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
        self._start_prefect()

    # -- scene-owned Prefect (needed by the default export workflow) -----

    def _start_prefect(self):
        print(
            "[测试] 启动本场景独占的 Prefect server/worker（端口 {}、状态目录 output/run/prefect），"
            "用于不带 service 参数运行默认导出 workflow。".format(PREFECT_PORT),
            flush=True,
        )
        with closing(docker_connection().client()) as client:
            for container in client.api.containers():
                for binding in container.get("Ports") or []:
                    assert binding.get("PublicPort") != PREFECT_PORT, (
                        "Prefect port {} was allocated by {}".format(
                            PREFECT_PORT,
                            (container.get("Names") or [container.get("Id", "?")])[
                                0
                            ].lstrip("/"),
                        )
                    )
        self.cli(
            "wcs_exp", ["prefect", "server", "start", "-d", "--server-only"], "prefect-server-start"
        )
        settings = load_settings(self.work)
        url = settings.require("PREFECT_API_URL").rstrip("/")
        deadline = time.time() + 120
        while time.time() < deadline:
            try:
                response = httpx.get(
                    url + "/health", trust_env=False, timeout=2
                )
                if response.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        else:
            raise RuntimeError("scene Prefect API did not become healthy")
        from prefect.client.schemas.actions import WorkPoolCreate
        from prefect.exceptions import ObjectNotFound
        from prefect.workers.process import ProcessWorker

        with prefect_client(settings) as connection:
            try:
                connection.read_work_pool(PREFECT_POOL)
            except ObjectNotFound:
                connection.create_work_pool(
                    WorkPoolCreate(
                        name=PREFECT_POOL,
                        type="process",
                        base_job_template=ProcessWorker.get_default_base_job_template(),
                    )
                )
        worker_cwd = self.work / "worker-cwd"
        worker_cwd.mkdir()
        # Concurrent site scenes share /tmp; another user's pre-existing
        # /tmp/runner_storage is not writable by us and must not be modified.
        # Give this scene's Prefect worker its own temp root.
        worker_tmp = self.work / "tmp"
        worker_tmp.mkdir(exist_ok=True)
        with (
            prefect_context(settings) as config,
            (self.work / "worker.log").open("ab") as log,
        ):
            worker_env = subprocess_environment(config)
            worker_env.update(
                TMPDIR=str(worker_tmp),
                TMP=str(worker_tmp),
                TEMP=str(worker_tmp),
            )
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "prefect",
                    "worker",
                    "start",
                    "--pool",
                    PREFECT_POOL,
                ],
                cwd=worker_cwd,
                env=worker_env,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        (self.work / "worker.json").write_text(
            json.dumps(
                {"pid": process.pid, "created": psutil.Process(process.pid).create_time()}
            )
        )
        deadline = time.time() + 120
        while time.time() < deadline:
            if process.poll() is not None:
                raise RuntimeError(
                    "scene Prefect worker exited with {}".format(process.returncode)
                )
            with prefect_client(settings) as connection:
                if connection.read_workers_for_work_pool(PREFECT_POOL):
                    break
            time.sleep(1)
        else:
            raise RuntimeError("scene Prefect worker did not register")
        print("[测试] Prefect server/worker 已就绪。", flush=True)

    def _stop_prefect(self):
        global PREFECT_PORT
        if (self.work / ".env").exists():
            value = load_settings(self.work).values.get("PREFECT_SERVER_API_PORT")
            PREFECT_PORT = int(value) if value else None
        worker = self.work / "worker.json"
        if not (self.work / ".env").exists() and not worker.exists():
            return
        if worker.exists():
            try:
                recorded = json.loads(worker.read_text())
                pid = recorded["pid"]
                if abs(psutil.Process(pid).create_time() - recorded["created"]) > 0.01:
                    raise ProcessLookupError("worker pid was reused")
                try:
                    os.killpg(os.getpgid(pid), 15)
                except (ProcessLookupError, PermissionError):
                    os.kill(pid, 15)
                for _ in range(100):
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.1)
                else:
                    try:
                        os.killpg(os.getpgid(pid), 9)
                    except (ProcessLookupError, PermissionError):
                        os.kill(pid, 9)
            except (KeyError, ValueError, ProcessLookupError, psutil.NoSuchProcess):
                pass
        if (self.work / ".env").exists():
            try:
                self.cli(
                    "wcs_exp",
                    ["prefect", "server", "stop"],
                    "reset-prefect-server",
                )
            except RuntimeError as error:
                print(f"[清理警告] Prefect server 停止请求失败：{error}", flush=True)
        if PREFECT_PORT is None:
            return
        deadline = time.time() + 60
        while time.time() < deadline:
            probe = socket.socket()
            try:
                probe.bind(("127.0.0.1", PREFECT_PORT))
            except OSError:
                time.sleep(0.5)
            else:
                probe.close()
                return
            finally:
                try:
                    probe.close()
                except OSError:
                    pass
        raise RuntimeError(f"scene Prefect port {PREFECT_PORT} is still in use")

    # -- export ----------------------------------------------------------

    def _container(self, service):
        result = self.execute(
            service,
            ["sh", "-c", "sha256sum /exports/* | sed 's#/exports/##' | sort"],
            "container-export-hash",
        )
        return Path(result["stdout"]).read_text()

    def _container_path_test(self, service, expression, label):
        self.execute(service, ["sh", "-c", expression], label)

    def _container_stage_count(self, service, label):
        result = self.execute(
            service,
            ["sh", "-c", "ls -d /var/lib/wcs-exports/batch.* 2>/dev/null | wc -l"],
            label,
        )
        return int(Path(result["stdout"]).read_text().strip())

    def _assert_label_unique(self):
        with closing(docker_connection().client()) as client:
            containers = client.containers.list(
                filters={
                    "label": "com.docker.compose.project={}".format(
                        self.projects()["website"]
                    )
                }
            )
        candidates = [
            (c.labels.get("com.docker.compose.service"), c.labels.get(EXPORT_LABEL))
            for c in containers
            if c.labels.get(EXPORT_LABEL) == "true"
        ]
        names = {service for service, _ in candidates}
        assert names == {"target"}, (
            "export label must be on exactly the website target service: {}".format(
                candidates
            )
        )
        worker = next(
            (c for c in containers if c.labels.get("com.docker.compose.service") == "worker"),
            None,
        )
        assert worker is not None
        assert worker.labels.get(EXPORT_LABEL) != "true"

    def _validate_bundle(self, folder, *, site):
        for name in BUNDLE_FILES:
            path = folder / name
            assert path.is_file(), f"missing bundle artifact {name}"
        for name in INITIAL_FILES:
            assert (folder / name).read_bytes() == (site / "input" / name).read_bytes(), (
                f"{name} is not byte-identical to the adapter input"
            )
        assert (folder / "verified-routes.json").read_bytes() == (
            site / "scripts/verified-routes.json"
        ).read_bytes(), "verified route audit artifact changed"
        assert (folder / "openapi.native.yml").read_bytes(), "native OpenAPI is empty"
        generation = (folder / "native-generation.log").read_text()
        assert "native_paths=170" in generation, generation
        assert "native_operations=249" in generation, generation
        report = json.loads((folder / "endpoint-exclusions-report.json").read_text())
        expected_rules = len(
            json.loads((site / "scripts/endpoint-exclusions.json").read_text())
        )
        assert len(report["rules"]) == expected_rules, report["rules"]
        assert all(
            rule["matched_routes"] and rule["removed_methods"]
            for rule in report["rules"]
        ), report["rules"]
        receipt = json.loads((folder / "bundle.json").read_text())
        assert receipt.get("version") == 1 and receipt.get("website") == SITE
        present = {path.name for path in folder.iterdir() if path.is_file()}
        assert present == set(receipt["files"]) | {"bundle.json"}, (
            sorted(present),
            sorted(set(receipt["files"]) | {"bundle.json"}),
        )
        for name, expected in receipt["files"].items():
            path = folder / name
            assert path.is_file(), f"receipt names missing file {name}"
            data = path.read_bytes()
            assert len(data) == expected["bytes"], f"{name} byte size differs"
            assert hashlib.sha256(data).hexdigest() == expected["sha256"], (
                f"{name} hash differs from bundle receipt"
            )
        return receipt

    def _validate_routes(self, folder, site):
        import fnmatch

        raw = json.loads((folder / "endpoints.raw.json").read_text())
        filtered = json.loads((folder / "endpoints.json").read_text())
        rules = json.loads((site / "scripts/endpoint-exclusions.json").read_text())
        assert raw.get("website") == SITE and filtered.get("website") == SITE
        raw_rows = raw["endpoints"]
        filtered_rows = filtered["endpoints"]
        assert raw_rows and filtered_rows
        excluded = 0
        for rule in rules:
            matched = [
                row for row in raw_rows if fnmatch.fnmatchcase(row["path"], rule["path"])
            ]
            assert matched, f"exclusion rule {rule['path']} matched no raw route"
            removed = 0
            for row in matched:
                scope = {method.upper() for method in rule.get("methods", row["methods"])}
                removed += len([m for m in row["methods"] if m.upper() in scope])
                for other in filtered_rows:
                    if other["path"] != row["path"]:
                        continue
                    remaining = scope & set(row["methods"])
                    assert not remaining & set(other["methods"]), (
                        "excluded method still delivered: {} {}".format(
                            other["path"], other["methods"]
                        )
                    )
            assert removed, f"exclusion rule {rule['path']} removed no method"
            excluded += removed
        for row in filtered_rows:
            origin = [
                candidate
                for candidate in raw_rows
                if candidate["path"] == row["path"]
                and set(row["methods"]) <= set(candidate["methods"])
            ]
            assert origin, f"filtered route {row['path']} has no raw origin"
            original = origin[0]
            assert all(
                value == original.get(key)
                for key, value in row.items()
                if key not in ("methods", "path")
            ), f"metadata changed for {row['path']}"
        coverage = json.loads((folder / "native-coverage.json").read_text())
        assert coverage["openapi"]["path_count"] == 170
        assert coverage["openapi"]["operation_count"] == 249
        assert coverage["raw_inventory"]["paths"] == len(raw_rows)
        raw_pairs = {(row["path"], method) for row in raw_rows for method in row["methods"]}
        filtered_pairs = {
            (row["path"], method) for row in filtered_rows for method in row["methods"]
        }
        for method, path in (
            ("POST", "/api/v1/sec/upload/item/{itemId}"),
            ("POST", "/api/v1/sec/item/searchStats/general"),
            ("GET", "/api/v1/share/search/query"),
            ("GET", "/api/v1/sec/addonrunconfig"),
            ("POST", "/internal/pubsub"),
            ("GET", "/api/v1/admin/info/system"),
        ):
            assert (path, method) in raw_pairs, f"raw inventory missing {method} {path}"
        for method, path in (
            ("GET", "/api/v1/sec/addonrunconfig"),
            ("POST", "/internal/pubsub"),
            ("GET", "/api/v1/admin/info/system"),
        ):
            assert (path, method) not in filtered_pairs
        for method, path in (
            ("GET", "/api/v1/sec/share"),
            ("POST", "/api/v1/sec/share"),
            ("GET", "/api/v1/sec/downloadAll/file/{id}"),
            ("HEAD", "/api/v1/sec/downloadAll/file/{id}"),
            ("GET", "/api/v1/sec/ws"),
            ("GET", "/api/v1/share/search/query"),
            ("POST", "/api/v1/share/search/query"),
            ("GET", "/api/v1/share/search/stats"),
            ("POST", "/api/v1/share/search/stats"),
        ):
            assert (path, method) in filtered_pairs, (
                f"retained route missing: {method} {path}"
            )
        assert not any(path == "/api/v1/sec/upload/{itemId}" for path, _ in raw_pairs)
        print(
            "[通过] 导出路由：原生 OpenAPI 170 paths/249 ops，原始 {} paths/{} ops，"
            "筛除 {} methods，筛选后 {} paths/{} ops。".format(
                coverage["raw_inventory"]["paths"],
                coverage["raw_inventory"]["operations"],
                excluded,
                len(filtered_rows),
                len(filtered_pairs),
            ),
            flush=True,
        )

    def export(self):
        site = self.repo / "docker/websites" / SITE
        entry = self.repo / "workflows/testsuite/export.py"
        print(
            "[测试] 用默认 workflow（不传 service）按 {} 标签发现导出服务，并验证"
            "容器原子发布边界、成功复制后的五件套同批次、排除规则与真实 schema。".format(EXPORT_LABEL),
            flush=True,
        )
        workflow = self.cli(
            "wcs_exp",
            ["workflow", "run", f"{entry}:run", str(self.experiment)],
            "export-workflow",
        )
        assert workflow["state_type"] == "COMPLETED", workflow
        destination = self.experiment / "exports"
        self._assert_label_unique()
        host_receipt = self._validate_bundle(destination, site=site)
        self._validate_routes(destination, site)
        assert destination.is_dir() and not destination.is_symlink(), destination
        host_before = _dir_hashes(destination)
        self.exp(
            [
                "copy",
                "in",
                str(self.experiment),
                "ground/ground",
                str(destination / "schema.json"),
                "/workspace/exports-schema.json",
            ],
            "copy-export-schema",
        )
        self.check("schema")
        service = EXPORT_SELECTOR

        print(
            "[测试] 在容器内分别注入路由后、发布前、发布边界失败；旧批次哈希与可消费性必须不变。",
            flush=True,
        )
        before = self._container(service)
        batches = self._container_stage_count(service, "container-batches-before")
        for variable, label in (
            ("WCS_EXPORT_FAIL_AFTER_ROUTES", "after-routes"),
            ("WCS_EXPORT_FAIL_BEFORE_PUBLISH", "before-publish"),
            ("WCS_EXPORT_FAIL_DURING_PUBLISH", "during-publish"),
        ):
            self.execute(
                service,
                ["sh", "-c", f"{variable}=1 sh /opt/wcs/export.sh"],
                "export-fail-" + label,
                expected=1,
            )
            assert self._container(service) == before, (
                f"export failure {label} changed the published bundle"
            )
            assert (
                self._container_stage_count(service, f"container-batches-{label}")
                == batches
            ), f"export failure {label} left a staging batch"
            self._container_path_test(
                service,
                "test ! -L /var/lib/wcs-exports/current.next && test ! -e /var/lib/wcs-exports/current.next",
                f"container-next-{label}",
            )
        self.execute(
            service, ["sh", "/opt/wcs/export.sh"], "export-retry"
        )
        assert self._container_stage_count(service, "container-batches-retry") == batches
        assert _dir_hashes(destination) == host_before, (
            "container-side failure changed the published host bundle"
        )
        # Only container commands ran after host_before was captured; the host
        # copy was not exercised during these faults. The baseline collector
        # copies directly into exports and offers NO interrupted-copy rollback.
        # Container publication remains atomic; do not infer host atomicity.
        retry = self.work / "exports-retry"
        retry.mkdir()
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                service,
                "/exports/.",
                str(retry),
            ],
            "copy-out-container-reread",
        )
        receipt = self._validate_bundle(retry, site=site)
        self._validate_routes(retry, site)
        print(
            "[通过] 默认 workflow 标签发现、容器侧三种发布边界失败与容器批次复读均通过；"
            "宿主默认 copy 非事务性，不保证中断后的旧包完整。成功复制批次 {}（{} 个文件哈希一致），"
            "容器复读批次 {}。".format(
                host_receipt["batch"],
                len(host_receipt["files"]),
                receipt["batch"],
            ),
            flush=True,
        )

    # -- isolation -------------------------------------------------------

    def isolation(self):
        print(
            "[测试] 同一 assembled 启动第二实例；同域名、同账号值同时运行，"
            "第一实例 marker 在第二实例不可见，reset 只释放两实例资源。",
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
        for mode in ("isolation-seed", "isolation"):
            self.exp(
                [
                    "exec",
                    str(other),
                    "ground/ground",
                    "--",
                    "python3",
                    "/workspace/check.py",
                    mode,
                ],
                "second-" + mode,
            )
        self.check("persistent")

    # -- reset -----------------------------------------------------------

    def _clean_scene_output(self):
        if not self.output.exists():
            return
        # Do not remove files this scene does not own. Supervisor status, phase
        # evidence, acceptance and review material all live in output/.
        keep = {
            "batch-status.json",
            "final-report.md",
            "work-order.json",
            "preflight.json",
            "acceptance.md",
            "supervisor",
            "serena-smoke",
        }
        owned_directories = {"run", "containers", "tmp", "__pycache__", ".pytest_cache"}
        for path in self.output.iterdir():
            if path.name in keep or path.name.startswith(("acceptance", "phase")):
                continue
            if path.name in owned_directories:
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                continue
            if path.is_symlink() or path.is_file():
                name = path.name
                is_result = name.endswith(
                    (".json", ".jsonl", ".stdout", ".stderr")
                )
                is_build_log = name.startswith(("build-", "pull-"))
                if is_result or is_build_log:
                    path.unlink()
            # Unknown directories are left untouched: they belong to the
            # supervisor, reviewers or later acceptance evidence.
        print(
            "[复位完成] 已清理本场景运行产物；保留 supervisor 状态/证据："
            + ", ".join(sorted(p.name for p in self.output.iterdir())),
            flush=True,
        )

    def reset(self, force=False, keep_output=False):
        second = self.work / "second"
        second_projects = []
        # ``wcs-resource-manager compose render`` writes only the compose
        # fragments and experiment.yaml into the destination; the project
        # list is in the command's JSON envelope recorded by the scene CLI.
        render = self.output / "render-second.json"
        if render.exists():
            second_projects = [
                item["name"]
                for item in json.loads(render.read_text())["data"]["projects"]
            ]
        self._stop_prefect()
        # The supervisor keeps batch status, preflight, work-order and review
        # evidence in this same output directory, so the generic full rmtree is
        # replaced by a whitelist-preserving cleanup below.
        super().reset(force=force, keep_output=True)
        if not keep_output:
            self._clean_scene_output()
        if second_projects:
            with closing(docker_connection().client()) as client:
                for project in second_projects:
                    filters = {"label": f"com.docker.compose.project={project}"}
                    assert not client.containers.list(all=True, filters=filters)
                    assert not client.networks.list(filters=filters)
                    assert not client.volumes.list(filters=filters)
            print(
                "[复位完成] 第二实例的容器、网络与卷已全部释放："
                + ", ".join(second_projects),
                flush=True,
            )
